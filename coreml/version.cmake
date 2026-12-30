# Include after both targets exist. The pinned MaaUtils version.cmake formerly
# applied a different -DMAA_VERSION to *every* source file on each Alpha.
set_property(SOURCE "${MAAUTILS_DIR}/source/Logger/Logger.cpp" TARGET_DIRECTORY MaaUtils
             APPEND PROPERTY COMPILE_DEFINITIONS "MYGO_RUNTIME_VERSION=\"${MAA_HASH_VERSION}\"")
target_compile_options(MaaCore PRIVATE -include MacVersion.h)
set_property(SOURCE MacVersion.cpp APPEND PROPERTY
             COMPILE_DEFINITIONS "MYGO_RUNTIME_VERSION=\"${MAA_HASH_VERSION}\"")

# Do not import changing version strings into otherwise stable ThinLTO modules.
set_property(SOURCE "${MAAUTILS_DIR}/source/Logger/Logger.cpp" TARGET_DIRECTORY MaaUtils
             APPEND PROPERTY COMPILE_OPTIONS -fno-lto)
set_property(SOURCE MacVersion.cpp APPEND PROPERTY COMPILE_OPTIONS -fno-lto)
if(MYGO_LTO_CACHE)
    foreach(target MaaUtils MaaCore)
        target_link_options(${target} PRIVATE "-Wl,-cache_path_lto" "-Xlinker" "${MYGO_LTO_CACHE}")
    endforeach()
endif()
