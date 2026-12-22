"""The sole owner of model weights and the Metal inference context."""
import base64
import gc
import json
import os
import queue
import sys
import threading
import time
import wave
from pathlib import Path

from performance import elapsed_ms, monotonic_ns, timestamp
from generation_profile import PROFILE_NAME, SAMPLING, SEED, generate_audio
from reference_conditioning import ReferenceConditioner

# Preserve a dedicated protocol stream even when native libraries write to stdout.
protocol = os.fdopen(os.dup(sys.stdout.fileno()), 'w', buffering=1)
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
requests = queue.Queue()
cancelled = set()
request_lock = threading.Lock()
active_request = None
parent = os.getppid()


def send(**message):
    protocol.write(json.dumps(message) + '\n')


def timed_metrics(**fields):
    return dict(worker_monotonic_ms=round(monotonic_ns() / 1_000_000, 3), worker_timestamp=timestamp(), **fields)


def trace(event, job_id=None, **metrics):
    send(type='trace', event=event, id=job_id, metrics=timed_metrics(**metrics))


def memory(mx):
    values = {}
    for name in ('active', 'peak', 'cache'):
        getter = getattr(mx, f'get_{name}_memory', None)
        if getter:
            try:
                values[f'mlx_{name}_bytes'] = int(getter())
            except (RuntimeError, ValueError):
                pass
    return values


def watch_parent():
    global active_request
    for line in sys.stdin:
        message = json.loads(line)
        with request_lock:
            if message.get('type') == 'cancel':
                if active_request == message['id']:
                    cancelled.add(message['id'])
            else:
                if message.get('type') != 'quit':
                    active_request = message['id']
                requests.put(message)
    # Parent exited or closed the pipe, including while MLX is busy.
    os._exit(0)


def check_parent():
    while os.getppid() == parent:
        time.sleep(0.5)
    os._exit(0)


def synthesize(model, mx, np, request, conditioner):
    global active_request
    job_id = request['id']
    destination = Path(request['destination'])
    temp = destination.with_suffix('.partial')
    started = monotonic_ns()
    reset_peak = getattr(mx, 'reset_peak_memory', None)
    if reset_peak:
        try:
            reset_peak()
        except (RuntimeError, ValueError):
            pass
    max_tokens = (model.generate_config or {}).get('max_new_tokens') or 2048
    context_limit = model.config.talker_config.max_position_embeddings
    text_tokens = len(model.tokenizer.encode(request['text']))
    mode = request.get('synthesis_mode', 'custom')
    instruction_tokens = len(model.tokenizer.encode(request['instruct'])) if mode == 'custom' and request['instruct'] else 0
    reference = request.get('reference')
    reference_tokens = 0
    if mode == 'icl':
        reference_tokens = len(model.tokenizer.encode(reference['transcript'])) + int(reference['seconds'] * 12.5) + 1
    seed = request.get('seed', SEED)
    trace('inference_start', job_id, queue_ms=elapsed_ms(request['submitted_ns'], started),
          sampling_profile=PROFILE_NAME, seed=seed, reference_tokens=reference_tokens, max_tokens=max_tokens,
          text_tokens=text_tokens, instruction_tokens=instruction_tokens, context_limit=context_limit,
          **dict(SAMPLING, repetition_penalty=max(SAMPLING['repetition_penalty'], 1.5) if mode == 'icl' else SAMPLING['repetition_penalty']), **memory(mx))
    first_yield = None
    rate = None
    frames = 0
    packet_count = 0
    output_tokens = 0
    kind = 'done'
    error_text = ''
    try:
        if text_tokens + instruction_tokens + reference_tokens + max_tokens + 64 > context_limit:
            raise ValueError('Section and instruction exceed the model context budget')
        with wave.open(str(temp), 'wb') as output:
            if job_id in cancelled:
                raise InterruptedError('Generation cancelled')
            if mode == 'custom':
                generation = generate_audio(model, mx, request['text'], request['speaker'], request['language'], request['instruct'], seed)
            else:
                conditioning = conditioner.prepare(model, reference)
                trace('reference_conditioning', job_id, **conditioning)
                generation = conditioner.generate(model, mx, request['text'], request['language'], mode, reference)
            try:
                for result in generation:
                    if first_yield is None:
                        first_yield = elapsed_ms(started)
                        trace('first_synthesis_yield', job_id, first_yield_ms=first_yield, **memory(mx))
                    if job_id in cancelled:
                        raise InterruptedError('Generation cancelled')
                    if rate is None:
                        rate = int(result.sample_rate)
                        output.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
                    if int(result.sample_rate) != rate:
                        raise RuntimeError('Unexpected audio sample-rate change')
                    audio = np.asarray(result.audio, dtype=np.float32).reshape(-1)
                    pcm = (np.clip(audio, -1, 1) * 32767).astype('<i2').tobytes()
                    output.writeframes(pcm)
                    count = len(pcm) // 2
                    output_tokens += int(result.token_count)
                    if count:
                        packet_count += 1
                        if request.get('stream_playback'):
                            send(type='packet', id=job_id, rate=rate, offset=frames, frames=count,
                                 pcm=base64.b64encode(pcm).decode('ascii'), sent_ns=monotonic_ns())
                        frames += count
            finally:
                if job_id in cancelled:
                    generation.close()
                    model.speech_tokenizer.decoder.reset_streaming_state()
                    mx.clear_cache()
            if job_id in cancelled:
                raise InterruptedError('Generation cancelled')
            if not frames:
                raise RuntimeError('The model returned no audio')
            if output_tokens >= max_tokens:
                raise RuntimeError('The section reached the model generation limit; its audio may be incomplete')
        temp.replace(destination)
    except InterruptedError as error:
        kind, error_text = 'cancelled', str(error)
        temp.unlink(missing_ok=True)
    except Exception as error:
        kind, error_text = 'error', str(error)
        temp.unlink(missing_ok=True)
    finally:
        duration = elapsed_ms(started)
        audio_ms = round(frames * 1000 / rate, 3) if rate else 0
        metrics = timed_metrics(inference_ms=duration, audio_ms=audio_ms, packets=packet_count,
                                output_codec_tokens=output_tokens, ended_below_limit=kind == 'done' and output_tokens < max_tokens,
                                **memory(mx))
        if first_yield is not None:
            metrics['first_yield_ms'] = first_yield
        if audio_ms:
            metrics['rtf'] = round(duration / audio_ms, 4)
        with request_lock:
            cancelled.discard(job_id)
            active_request = None
        send(type=kind, id=job_id, error=error_text, metrics=metrics)


def main():
    global active_request
    started = monotonic_ns()
    threading.Thread(target=watch_parent, daemon=True).start()
    threading.Thread(target=check_parent, daemon=True).start()
    trace('worker_initializing')
    try:
        import numpy as np
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model
        loading = monotonic_ns()
        trace('model_loading', import_ms=elapsed_ms(started, loading))
        model = load_model(Path(sys.argv[1]))
        send(type='ready', speakers=model.get_supported_speakers(),
             metrics=timed_metrics(model_load_ms=elapsed_ms(loading), worker_ready_ms=elapsed_ms(started), **memory(mx)))
    except Exception as error:
        send(type='fatal', error=str(error), metrics=timed_metrics(duration_ms=elapsed_ms(started)))
        return
    model_kind = 'custom'
    conditioner = ReferenceConditioner()
    while True:
        request = requests.get()
        if request.get('type') == 'quit':
            return
        target = 'custom' if request.get('synthesis_mode', 'custom') == 'custom' else 'base'
        if model_kind != target:
            switching = monotonic_ns()
            trace('model_switch_start', request['id'], target=target)
            # Release all model and waveform references before allocating the other checkpoint.
            model = None
            conditioner = ReferenceConditioner()
            model_kind = None
            gc.collect()
            mx.clear_cache()
            trace('model_unloaded', request['id'], **memory(mx))
            try:
                if request['id'] in cancelled:
                    raise InterruptedError('Generation cancelled')
                model = load_model(Path(sys.argv[1 if target == 'custom' else 2]))
                if getattr(model.config, 'tts_model_type', None) != ('custom_voice' if target == 'custom' else 'base'):
                    raise ValueError('Unexpected model checkpoint type')
                model_kind = target
                trace('model_switch_complete', request['id'], target=target,
                      duration_ms=elapsed_ms(switching), **memory(mx))
            except Exception as error:
                model = None
                gc.collect()
                mx.clear_cache()
                with request_lock:
                    cancelled.discard(request['id'])
                    active_request = None
                send(type='cancelled' if isinstance(error, InterruptedError) else 'error', id=request['id'],
                     error=str(error), metrics=timed_metrics(duration_ms=elapsed_ms(switching)))
                continue
        synthesize(model, mx, np, request, conditioner)


if __name__ == '__main__':
    main()
