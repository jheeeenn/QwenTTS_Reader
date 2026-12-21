"""The sole owner of model weights and the Metal inference context."""
import json
import os
import queue
import sys
import threading
import wave
from pathlib import Path

# Preserve a dedicated protocol stream even when native libraries write to stdout.
protocol = os.fdopen(os.dup(sys.stdout.fileno()), 'w', buffering=1)
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
requests = queue.Queue()
cancelled = set()
parent = os.getppid()


def send(**message):
    protocol.write(json.dumps(message) + '\n')


def watch_parent():
    for line in sys.stdin:
        message = json.loads(line)
        if message.get('type') == 'cancel':
            cancelled.add(message['id'])
        else:
            requests.put(message)
    # Parent exited or closed the pipe, including while MLX is busy.
    os._exit(0)


def check_parent():
    import time
    while os.getppid() == parent:
        time.sleep(0.5)
    os._exit(0)


def main():
    threading.Thread(target=watch_parent, daemon=True).start()
    threading.Thread(target=check_parent, daemon=True).start()
    try:
        import numpy as np
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model
        model = load_model(Path(sys.argv[1]))
        send(type='ready', speakers=model.get_supported_speakers())
    except Exception as error:
        send(type='fatal', error=str(error))
        return
    while True:
        request = requests.get()
        if request.get('type') == 'quit':
            return
        destination = Path(request['destination'])
        temp = destination.with_suffix('.partial')
        try:
            with wave.open(str(temp), 'wb') as output:
                rate = None
                frames = 0
                generation = model.generate_custom_voice(
                    text=request['text'], speaker=request['speaker'], language=request['language'].lower(),
                    instruct=request['instruct'] or None, verbose=False, stream=True, streaming_interval=1.0,
                )
                for result in generation:
                    if request['id'] in cancelled:
                        generation.close()
                        model.speech_tokenizer.decoder.reset_streaming_state()
                        mx.clear_cache()
                        break
                    if rate is None:
                        rate = int(result.sample_rate)
                        output.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
                    if int(result.sample_rate) != rate:
                        raise RuntimeError('Unexpected audio sample-rate change')
                    audio = np.asarray(result.audio, dtype=np.float32).reshape(-1)
                    pcm = (np.clip(audio, -1, 1) * 32767).astype('<i2')
                    output.writeframes(pcm.tobytes())
                    frames += len(pcm)
                if request['id'] in cancelled:
                    raise InterruptedError('Generation cancelled')
                if not frames:
                    raise RuntimeError('The model returned no audio')
            temp.replace(destination)
            send(type='done', id=request['id'])
        except Exception as error:
            temp.unlink(missing_ok=True)
            send(type='error', id=request['id'], error=str(error))
        finally:
            cancelled.discard(request['id'])


if __name__ == '__main__':
    main()
