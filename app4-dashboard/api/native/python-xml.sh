#!/bin/sh
# Build against the same headers and ABI as the running Python interpreter.
set -eu
multiarch=$(dpkg-architecture -qDEB_HOST_MULTIARCH)
inc=/sources/expat/debian/tmp/usr/include
lib=/sources/expat/debian/tmp/usr/lib/$multiarch
pyinc=$(python -c 'import sysconfig; print(sysconfig.get_path("include"))')
suffix=$(python3-config --extension-suffix)
dest=$(python -c 'import sysconfig; print(sysconfig.get_config_var("DESTSHARED"))')
mkdir -p "/python$dest"
for module in pyexpat _elementtree; do
    test -f "$dest/$module$suffix"
    # shellcheck disable=SC2046
    cc -shared -fPIC \
        -I"$inc" -I"$inc/$multiarch" -I"$pyinc/internal" \
        $(python3-config --cflags) $(dpkg-buildflags --get CPPFLAGS) \
        $(dpkg-buildflags --get CFLAGS) $(dpkg-buildflags --get LDFLAGS) \
        "Python-$PYTHON_VERSION/Modules/$module.c" -L"$lib" -lexpat \
        -o "/python$dest/$module$suffix"
    strip --strip-unneeded "/python$dest/$module$suffix"
done
readelf -d "/python$dest/pyexpat$suffix" | grep -F 'Shared library: [libexpat.so.1]'
