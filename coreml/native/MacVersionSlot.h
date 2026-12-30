#pragma once

// A resource-only release may update this fixed-size field before ad-hoc signing.
// Keep callers from specializing string lengths for the original Alpha.
namespace {
[[clang::noinline, clang::optnone]] const char* packagedVersion() noexcept
{
    static const char field[160] __attribute__((section("__TEXT,__mygo_version"))) =
        "MaaMyGO-version:" MYGO_RUNTIME_VERSION;
    return field + sizeof("MaaMyGO-version:") - 1;
}
}
