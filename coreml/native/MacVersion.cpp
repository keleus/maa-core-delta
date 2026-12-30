#include "MacVersion.h"

const char* mygo::runtimeVersion() noexcept
{
    return MYGO_RUNTIME_VERSION;
}

const char* mygo::buildTimestamp() noexcept
{
    return __DATE__ " " __TIME__;
}
