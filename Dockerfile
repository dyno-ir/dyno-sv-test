
FROM ubuntu:26.04

ARG LLVM_VERSION=22

ENV DEBIAN_FRONTEND=noninteractive
ENV CC=clang-${LLVM_VERSION}
ENV CXX=clang++-${LLVM_VERSION}
ENV CXXFLAGS=-stdlib=libc++
ENV LDFLAGS=-stdlib=libc++
ENV PATH=/usr/local/bin:${PATH}

RUN apt-get update && apt-get install -y --no-install-recommends \
        make \
        git \
        autoconf \
        automake \
        bison \
        flex \
        gawk \
        texinfo \
        cmake \
        pkg-config \
        python3 \
        curl \
        wget \
        ca-certificates \
        gnupg \
        lsb-release \
        software-properties-common \
        zlib1g-dev \
        libexpat1-dev \
        libgmp-dev \
        libmpc-dev \
        libmpfr-dev \
        libfl2 \
        libfl-dev \
        device-tree-compiler \
        ccache \
        zstd \
        yosys \
        binutils-riscv64-unknown-elf \
        gcc-riscv64-unknown-elf \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://apt.llvm.org/llvm.sh -o /tmp/llvm.sh \
    && chmod +x /tmp/llvm.sh \
    && /tmp/llvm.sh "${LLVM_VERSION}" \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        "libc++-${LLVM_VERSION}-dev" \
        "libc++abi-${LLVM_VERSION}-dev" \
    && rm -f /tmp/llvm.sh \
    && rm -rf /var/lib/apt/lists/*

RUN ln -sf /usr/bin/riscv64-unknown-elf-as /usr/local/bin/riscv32-elf-as \
    && ln -sf /usr/bin/riscv64-unknown-elf-gcc /usr/local/bin/riscv32-elf-gcc \
    && ln -sf /usr/bin/riscv64-unknown-elf-objcopy /usr/local/bin/riscv32-elf-objcopy \
    && printf '#!/bin/sh\nexec /usr/bin/riscv64-unknown-elf-ld -m elf32lriscv "$@"\n' > /usr/local/bin/riscv32-elf-ld \
    && chmod +x /usr/local/bin/riscv32-elf-ld

RUN git config --system --add safe.directory '*'

RUN clang-${LLVM_VERSION} --version \
    && clang++-${LLVM_VERSION} --version \
    && riscv32-elf-gcc --version \
    && riscv32-elf-ld --version \
    && cmake --version \
    && yosys -V
