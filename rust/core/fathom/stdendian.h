/*
 * The byte-order header Fathom's tbprobe.c includes as "stdendian.h" (native DESIGN §8.8),
 * written for chess-trainer: Fathom's own copy is not vendored (it is marked public domain, not
 * MIT), and build.rs puts this directory on the include path instead.
 *
 * tbprobe.c needs only the byte order and 16-, 32- and 64-bit byte swaps (Syzygy files are
 * little-endian with some big-endian code words). Every target the app ships is little-endian;
 * a big-endian one stops here instead of misreading the tables.
 */
#ifndef CHESSCORE_FATHOM_STDENDIAN_H
#define CHESSCORE_FATHOM_STDENDIAN_H

#include <stdint.h>

#if defined(__BYTE_ORDER__) && defined(__ORDER_BIG_ENDIAN__) && \
    __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
#error "big-endian targets are not supported"
#endif

#ifndef _LITTLE_ENDIAN
#define _LITTLE_ENDIAN 1234
#endif
#ifndef _BIG_ENDIAN
#define _BIG_ENDIAN 4321
#endif
#ifndef _BYTE_ORDER
#define _BYTE_ORDER _LITTLE_ENDIAN
#endif

static inline uint16_t bswap16(uint16_t x)
{
    return (uint16_t)((x << 8) | (x >> 8));
}

static inline uint32_t bswap32(uint32_t x)
{
    return ((x & 0x000000ffu) << 24) | ((x & 0x0000ff00u) << 8) |
           ((x & 0x00ff0000u) >> 8) | ((x & 0xff000000u) >> 24);
}

static inline uint64_t bswap64(uint64_t x)
{
    return ((uint64_t)bswap32((uint32_t)x) << 32) | bswap32((uint32_t)(x >> 32));
}

#endif
