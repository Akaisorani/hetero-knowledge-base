#!/usr/bin/env bash
# Ubuntu 24.04 x86_64. Use a new scratch directory with verified archives,
# extracted private tool packages and no system-wide library changes.
set -euo pipefail
[[ $EUID != 0 && $(uname -m) == x86_64 && ! -e openGauss-server-6.0.0 && ! -e install ]]
umask 077
sha256sum -c <<'SUM'
c7b4bf3d38dc1ba5777b034a5ee8cadd3c1033b2bfbf8608c3fc7780bdfe6546  src.tar.gz
5a5daab37bfd1227e25fa1e3e74b94169ce87086cd21b4e68c48d853f024bcaf  deps.tar.gz
SUM
tar -xzf src.tar.gz
tar -xzf deps.tar.gz
export HOME=$PWD LC_ALL=C
export BINARYLIBS=$PWD/openGauss-third_party_binarylibs_openEuler_2203_x86_64
export GAUSSHOME=$PWD/install
export GCC_PATH=$BINARYLIBS/buildtools/gcc10.3
base=$PWD
export PATH=$GCC_PATH/gcc/bin:$base/tools/usr/bin:$PATH
export BISON_PKGDATADIR=$base/tools/usr/share/bison M4=$base/tools/usr/bin/m4
export LIBRARY_PATH=$base/tools/usr/lib/x86_64-linux-gnu:/usr/lib/x86_64-linux-gnu
export C_INCLUDE_PATH=/usr/include/x86_64-linux-gnu CPLUS_INCLUDE_PATH=/usr/include/x86_64-linux-gnu
export CPATH=$base/tools/usr/include:$base/tools/usr/include/x86_64-linux-gnu
export LD_LIBRARY_PATH=$GCC_PATH/gcc/lib64:$GCC_PATH/isl/lib:$GCC_PATH/mpc/lib:$GCC_PATH/mpfr/lib:$GCC_PATH/gmp/lib:$BINARYLIBS/kernel/dependency/openssl/comm/lib:$base/tools/usr/lib/x86_64-linux-gnu
mkdir hostlib
ln -s /usr/lib/x86_64-linux-gnu/libstdc++.so.6 hostlib/libstdc++.so.6
ln -s /usr/lib/x86_64-linux-gnu/libaio.so.1t64 hostlib/libaio.so.1
ln -sfn /usr/lib/x86_64-linux-gnu/libaio.so.1t64 tools/usr/lib/x86_64-linux-gnu/libaio.so
cd openGauss-server-6.0.0
export CODE_BASE=$PWD
# Use the glibc gettimeofday prototype and the private parser generators.
sed -i '/^extern int gettimeofday(struct timeval/d' src/include/communication/commproxy_interface.h
sed -i "s|/usr/bin/flex|$base/tools/usr/bin/flex|g; s|/usr/bin/bison|$base/tools/usr/bin/bison|g" src/common/interfaces/libpq/frontend_parser/Makefile
./configure --gcc-version=10.3.0 CC=g++ CFLAGS='-O0' --prefix="$GAUSSHOME" --3rd="$BINARYLIBS" --enable-thread-safety --without-readline --without-zlib >../configure.log 2>&1
nice -n 15 make FLEX=flex -sj1 >../make.log 2>&1
export LD_LIBRARY_PATH=$base/hostlib:$LD_LIBRARY_PATH
nice -n 15 make FLEX=flex install -sj1 >../install.log 2>&1
LD_LIBRARY_PATH=$GAUSSHOME/lib:$base/hostlib "$GAUSSHOME/bin/gaussdb" -V
sha256sum "$GAUSSHOME/bin/gaussdb"
