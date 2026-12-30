#include "MacVersion.h"
#include "MacVersionSlot.h"

const char* mygo::runtimeVersion() noexcept
{
    return packagedVersion();
}

const char* mygo::buildTimestamp() noexcept
{
    return __DATE__ " " __TIME__;
}
