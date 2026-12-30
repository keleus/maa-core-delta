#pragma once

#include <cstdint>
#include <filesystem>
#include <span>
#include <string_view>

namespace mygo
{
enum Model : int { Skill, Direction, Bars, Detection, Recognition, Count };

// Resource and OTA layers can override an ONNX file after initial registration.
void registerWeights(std::string_view name, const std::filesystem::path& path);
bool usesCoreML(std::string_view name);
bool enabled(Model model);
bool requestReview(Model model);
bool predict(Model model, std::span<const float> input, std::span<float> output);
}
