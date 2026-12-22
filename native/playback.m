// AVAudioEngine keeps packet boundaries invisible to the output device. The
// Python bridge serializes all calls; completion callbacks update atomics only.
#import <AVFoundation/AVFoundation.h>
#import <Foundation/Foundation.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>

@interface QwenEpoch : NSObject {
@public
    atomic_uint_fast64_t played;
}
@end
@implementation QwenEpoch
- (instancetype)init {
    if ((self = [super init])) atomic_init(&played, 0);
    return self;
}
@end

@interface QwenPlayback : NSObject {
@public
    uint64_t scheduled;
    uint64_t lastPosition;
}
@property(nonatomic, strong) QwenEpoch *epoch;
@property(nonatomic, strong) AVAudioEngine *engine;
@property(nonatomic, strong) AVAudioPlayerNode *node;
@property(nonatomic, strong) AVAudioUnitTimePitch *pitch;
@property(nonatomic, strong) AVAudioFormat *format;
@end
@implementation QwenPlayback
@end

void *qwen_player_create(double sampleRate) {
    @autoreleasepool {
        QwenPlayback *player = [[QwenPlayback alloc] init];
        player.epoch = [[QwenEpoch alloc] init];
        player.engine = [[AVAudioEngine alloc] init];
        player.node = [[AVAudioPlayerNode alloc] init];
        player.pitch = [[AVAudioUnitTimePitch alloc] init];
        player.pitch.pitch = 0;
        player.format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:sampleRate channels:1];
        if (!player.format) return NULL;
        [player.engine attachNode:player.node];
        [player.engine attachNode:player.pitch];
        [player.engine connect:player.node to:player.pitch format:player.format];
        [player.engine connect:player.pitch to:player.engine.mainMixerNode format:player.format];
        [player.engine prepare];
        return (__bridge_retained void *)player;
    }
}

void qwen_player_reset(void *handle) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge QwenPlayback *)handle;
        // Stopping a node may complete unsounded buffers. Ignore those callbacks.
        player.epoch = [[QwenEpoch alloc] init];
        [player.node stop];
        [player.pitch reset];
        player->scheduled = 0;
        player->lastPosition = 0;
    }
}

int qwen_player_append(void *handle, const int16_t *samples, uint32_t frames) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge QwenPlayback *)handle;
        if (!frames) return 0;
        AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:player.format frameCapacity:frames];
        if (!buffer) return 0;
        buffer.frameLength = frames;
        float *dest = buffer.floatChannelData[0];
        for (uint32_t i = 0; i < frames; i++) dest[i] = samples[i] / 32768.0f;
        const uint64_t end = player->scheduled + frames;
        QwenEpoch *epoch = player.epoch;
        [player.node scheduleBuffer:buffer completionCallbackType:AVAudioPlayerNodeCompletionDataPlayedBack completionHandler:^(AVAudioPlayerNodeCompletionCallbackType type) {
            uint_fast64_t previous = atomic_load(&epoch->played);
            while (previous < end && !atomic_compare_exchange_weak(&epoch->played, &previous, end)) {}
        }];
        player->scheduled = end;
        return 1;
    }
}

int qwen_player_start(void *handle) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge QwenPlayback *)handle;
        if (!player.engine.isRunning) {
            NSError *error = nil;
            if (![player.engine startAndReturnError:&error]) {
                fprintf(stderr, "Audio engine: %s\n", error.localizedDescription.UTF8String);
                return 0;
            }
        }
        [player.node play];
        return 1;
    }
}

void qwen_player_pause(void *handle) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge QwenPlayback *)handle;
        [player.node pause];
    }
}

void qwen_player_speed(void *handle, double rate) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge QwenPlayback *)handle;
        player.pitch.rate = (float)rate;
    }
}

void qwen_player_snapshot(void *handle, uint64_t *position, uint64_t *playedFrames, uint64_t *scheduledFrames) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge QwenPlayback *)handle;
        AVAudioTime *render = player.node.lastRenderTime;
        AVAudioTime *time = render ? [player.node playerTimeForNodeTime:render] : nil;
        if (time && time.sampleTimeValid && time.sampleTime >= 0 && time.sampleRate > 0) {
            uint64_t frame = (uint64_t)(time.sampleTime * player.format.sampleRate / time.sampleRate);
            if (frame > player->lastPosition) player->lastPosition = frame;
        }
        *playedFrames = atomic_load(&player.epoch->played);
        *scheduledFrames = player->scheduled;
        uint64_t next = MAX(player->lastPosition, *playedFrames);
        *position = MIN(next, player->scheduled);
    }
}

void qwen_player_destroy(void *handle) {
    @autoreleasepool {
        QwenPlayback *player = (__bridge_transfer QwenPlayback *)handle;
        [player.node stop];
        [player.engine stop];
    }
}
