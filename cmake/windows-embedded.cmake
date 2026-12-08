# Configure upstream's supported options; do not patch the engine source.
# A DLL isolates the bundled compression symbols from LanceDB's native libraries.
set(BUILD_SHARED_LBUG ON CACHE BOOL "Embed Ladybug through its in-process DLL" FORCE)
set(BUILD_STATIC_LBUG OFF CACHE BOOL "Avoid bundling duplicate compression symbols" FORCE)
