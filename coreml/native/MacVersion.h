#pragma once

// Keep the inline logger and version-reporting tasks identical across releases.
// One translation unit owns the actual string, including the Alpha commit.
#ifdef __cplusplus
namespace mygo
{
const char* runtimeVersion() noexcept;
const char* buildTimestamp() noexcept;
}
#define MAA_VERSION (::mygo::runtimeVersion())
#endif
