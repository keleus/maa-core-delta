// Locate assets next to this version of MaaCore. The official ONNX path
// always remains usable, including for a model replaced by a resource layer.
#import <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#import <CoreML/CoreML.h>

#include "MacModels.h"
#include "AsstCaller.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <mutex>
#include <string_view>

namespace
{
struct Spec
{
    const char* name;
    const char* source;
    int h;
    int w;
    int output_count;
};
constexpr Spec specs[] = {
    { "skill", "skill_ready_cls", 64, 64, 3 },
    { "direction", "deploy_direction_cls", 96, 96, 4 },
    { "bars", "operators_det", 640, 640, 5 * 8400 },
    { "det", "PaddleOCR/det", 544, 960, 544 * 960 },
    { "rec", "PaddleOCR/rec", 48, 320, 40 * 18710 },
};
static_assert(std::size(specs) == mygo::Count);

struct Slot
{
    std::mutex lock;
    std::filesystem::path source;
    MLModel* model = nil;
    bool failed = false;
    std::atomic<uint64_t> hits = 0;
    std::atomic<uint64_t> failures = 0;
    std::atomic<uint64_t> reviews = 0;
};
std::array<Slot, mygo::Count> slots;

struct Fingerprint
{
    int kind;
    const char* file; // empty for the original ONNX weights
    const char* digest;
};
#include "MacModelHashes.h"

bool matches(const std::filesystem::path& path, std::string_view expected)
{
    std::error_code ec;
    if (!std::filesystem::is_regular_file(std::filesystem::symlink_status(path, ec)) ||
        std::filesystem::file_size(path, ec) > 128 * 1024 * 1024 || ec) {
        return false;
    }
    NSData* data = [NSData dataWithContentsOfFile:[NSString stringWithUTF8String:path.c_str()]
                                         options:NSDataReadingMappedIfSafe error:nullptr];
    if (!data || data.length > UINT32_MAX || expected.size() != CC_SHA256_DIGEST_LENGTH * 2) {
        return false;
    }
    unsigned char sum[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, static_cast<CC_LONG>(data.length), sum);
    constexpr char hex[] = "0123456789abcdef";
    for (size_t i = 0; i < sizeof(sum); ++i) {
        if (hex[sum[i] >> 4] != expected[2 * i] || hex[sum[i] & 15] != expected[2 * i + 1]) {
            return false;
        }
    }
    return true;
}

MLModel* load(mygo::Model kind)
{
    const auto& spec = specs[kind];
    Dl_info info {};
    if (!dladdr(static_cast<const void*>(&slots), &info) || !info.dli_fname) {
        return nil;
    }
    const auto folder = std::filesystem::path(info.dli_fname).parent_path() / "resource" / "mygo-coreml";
    const auto path = folder / (std::string(spec.name) + ".mlmodelc");
    for (const auto& item : fingerprints) {
        if (item.kind == kind && !matches(*item.file ? path / item.file : slots[kind].source, item.digest)) {
            fprintf(stderr, "MaaMyGO: %s weights changed or missing, falling back to ONNX\n", spec.name);
            return nil;
        }
    }
    MLModelConfiguration* config = [MLModelConfiguration new];
    config.computeUnits = kind == mygo::Detection || kind == mygo::Recognition
        ? MLComputeUnitsCPUAndGPU : MLComputeUnitsCPUAndNeuralEngine;
    NSError* error = nil;
    NSURL* url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:path.c_str()]];
    MLModel* model = [MLModel modelWithContentsOfURL:url configuration:config error:&error];
    if (!model || model.modelDescription.inputDescriptionsByName.count != 1 ||
        model.modelDescription.outputDescriptionsByName.count != 1) {
        fprintf(stderr, "%s Core ML load failed: %s\n", spec.name, error ? error.localizedDescription.UTF8String : "bad I/O");
        return nil;
    }
    return model;
}

NSArray<NSNumber*>* outputShape(mygo::Model model)
{
    switch (model) {
    case mygo::Skill: return @[ @1, @3 ];
    case mygo::Direction: return @[ @1, @4 ];
    case mygo::Bars: return @[ @1, @5, @8400 ];
    case mygo::Detection: return @[ @1, @1, @544, @960 ];
    case mygo::Recognition: return @[ @1, @40, @18710 ];
    default: return nil;
    }
}

bool run(MLModel* model, mygo::Model kind, std::span<const float> input, std::span<float> output)
{
    const auto& spec = specs[kind];
    NSString* key = model.modelDescription.inputDescriptionsByName.allKeys.firstObject;
    NSString* outKey = model.modelDescription.outputDescriptionsByName.allKeys.firstObject;
    const int hw = spec.h * spec.w;
    NSError* error = nil;
    // Synchronous prediction. The caller owns this contiguous NCHW tensor.
    MLMultiArray* tensor = [[MLMultiArray alloc] initWithDataPointer:const_cast<float*>(input.data())
        shape:@[ @1, @3, @(spec.h), @(spec.w) ] dataType:MLMultiArrayDataTypeFloat32
        strides:@[ @(3 * hw), @(hw), @(spec.w), @1 ] deallocator:nil error:&error];
    if (!tensor) {
        return false;
    }
    MLDictionaryFeatureProvider* features = [[MLDictionaryFeatureProvider alloc]
        initWithDictionary:@{ key: [MLFeatureValue featureValueWithMultiArray:tensor] } error:&error];
    if (!features) {
        return false;
    }
    // Let Core ML write straight into FastDeploy's contiguous FP32 storage.
    // It may decline the backing. Keep the checked strided copy in that case.
    MLMultiArray* backing = nil;
    if (kind == mygo::Recognition || kind == mygo::Detection) {
        NSArray* strides = kind == mygo::Recognition ? @[ @(40 * 18710), @18710, @1 ]
                                                     : @[ @(544 * 960), @(544 * 960), @960, @1 ];
        backing = [[MLMultiArray alloc] initWithDataPointer:output.data()
            shape:outputShape(kind) dataType:MLMultiArrayDataTypeFloat32 strides:strides deallocator:nil error:&error];
    }
    id<MLFeatureProvider> prediction = nil;
    if (backing) {
        MLPredictionOptions* options = [MLPredictionOptions new];
        options.outputBackings = @{ outKey: backing };
        prediction = [model predictionFromFeatures:features options:options error:&error];
    }
    if (!prediction) {
        prediction = [model predictionFromFeatures:features error:&error];
    }
    MLMultiArray* result = [prediction featureValueForName:outKey].multiArrayValue;
    if (!result || result.dataType != MLMultiArrayDataTypeFloat32 || result.count != spec.output_count ||
        ![result.shape isEqualToArray:outputShape(kind)] || result.strides.count != result.shape.count) {
        fprintf(stderr, "%s Core ML inference failed: %s\n", spec.name,
                error ? error.localizedDescription.UTF8String : "unexpected output");
        return false;
    }
    if (result == backing) {
        return std::ranges::all_of(output, [](float x) { return std::isfinite(x); });
    }
    // Handle padded rows without changing the logical order of the tensor.
    const NSInteger width = result.shape.lastObject.integerValue;
    const NSInteger rows = result.count / width;
    const NSInteger pitch = rows == 1 ? width : result.strides[result.shape.count - 2].integerValue;
    if (result.strides.lastObject.integerValue != 1 || pitch < width) {
        return false;
    }
    NSInteger stride = pitch;
    for (NSInteger i = static_cast<NSInteger>(result.shape.count) - 2; i >= 0; --i) {
        NSInteger dim = result.shape[i].integerValue;
        if (dim > 1 && result.strides[i].integerValue != stride) {
            return false;
        }
        stride *= dim;
    }
    __block bool copied = false;
    [result getBytesWithHandler:^(const void* bytes, NSInteger size) {
        if (bytes && size / static_cast<NSInteger>(sizeof(float)) >= (rows - 1) * pitch + width) {
            for (NSInteger i = 0; i < rows; ++i) {
                std::memcpy(output.data() + i * width, static_cast<const float*>(bytes) + i * pitch, width * sizeof(float));
            }
            copied = true;
        }
    }];
    if (!copied || !std::ranges::all_of(output, [](float x) { return std::isfinite(x); })) {
        fprintf(stderr, "Core ML %s invalid tensor (%ld x %ld, pitch %ld, copied %d)\n",
                spec.name, rows, width, pitch, copied);
        return false;
    }
    return true;
}

// Tiny numerical differences can change the winning class. Retain the
// original ONNX decision for close scores, including ties between negatives.
bool closeSkillScores(std::span<const float> logits)
{
    std::array<float, 3> sorted;
    std::copy(logits.begin(), logits.end(), sorted.begin());
    std::ranges::sort(sorted);
    const float runner_up = std::exp(sorted[1] - sorted[2]);
    const float sum = 1.f + runner_up + std::exp(sorted[0] - sorted[2]);
    return (1.f - runner_up) / sum < 0.05f;
}
}

void mygo::registerWeights(std::string_view name, const std::filesystem::path& path)
{
    for (int i = 0; i < Count; ++i) {
        if (specs[i].source == name) {
            auto& slot = slots[i];
            std::lock_guard guard(slot.lock);
            if (slot.source != path) {
                slot.source = path;
                slot.model = nil;
                slot.failed = false;
            }
            return;
        }
    }
}

bool mygo::usesCoreML(std::string_view name)
{
    for (int i = 0; i < Count; ++i) {
        if (specs[i].source == name) {
            return enabled(static_cast<Model>(i));
        }
    }
    return false;
}

bool mygo::enabled(Model model)
{
    static const bool disabled = [] {
        const auto value = std::getenv("MAA_MYGO_DISABLE_COREML");
        return value && std::string_view(value) == "1";
    }();
    return !disabled && model >= Skill && model < Count;
}

bool mygo::requestReview(Model model)
{
    ++slots[model].reviews;
    return true;
}

bool mygo::predict(Model model, std::span<const float> input, std::span<float> output)
{
    const Spec& spec = specs[model];
    if (!enabled(model) || input.size() != size_t(3 * spec.h * spec.w) || output.size() != size_t(spec.output_count)) {
        return false;
    }
    auto& slot = slots[model];
    std::lock_guard guard(slot.lock);
    if (slot.failed || slot.source.empty()) {
        return false;
    }
    @autoreleasepool {
        @try {
            if (!slot.model) {
                try {
                    slot.model = load(model);
                }
                catch (const std::exception&) {
                    slot.model = nil;
                }
            }
            if (slot.model && run(slot.model, model, input, output)) {
                if (model == Direction) {
                    // Restore the original model's final LogSoftmax(axis=1).
                    const float peak = *std::max_element(output.begin(), output.end());
                    float total = 0;
                    for (float value : output) {
                        total += std::exp(value - peak);
                    }
                    for (float& value : output) {
                        value -= peak + std::log(total);
                    }
                }
                ++slot.hits;
                return model != Skill || !closeSkillScores(output) || !requestReview(model);
            }
        }
        @catch (NSException* exception) {
            fprintf(stderr, "%s Core ML exception: %s\n", spec.name, exception.name.UTF8String);
        }
        ++slot.failures;
        slot.failed = true;
        return false;
    }
}

// Allow the compatibility checks to distinguish real predictions from fallback.
extern "C" uint64_t ASSTAPI MaaMyGOModelCountV1(int32_t model, int32_t counter)
{
    if (model < 0 || model >= mygo::Count) {
        return 0;
    }
    switch (counter) {
    case 0: return slots[model].hits.load();
    case 1: return slots[model].failures.load();
    case 2: return slots[model].reviews.load();
    default: return 0;
    }
}
