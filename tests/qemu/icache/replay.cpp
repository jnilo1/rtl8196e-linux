// SPDX-License-Identifier: GPL-2.0-only
// Read a boot interval and a measured interval. Both placements start cold
// and keep independent LRU state across the boundary.
#include <array>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <vector>
#include <zlib.h>

using Word = uint32_t;
using Count = uint64_t;
constexpr Word ram = 0x80000000;
constexpr Word limit = ram + (32u << 20);
constexpr Word sets = 512;

struct Model {
    struct Ways { Word mru, lru; };
    Ways cache[sets]{};
    Count k_fetch{}, k_miss{}, k_insn{}, u_fetch{}, u_miss{}, u_insn{}, i_insn{};

    void fetch(Word token, bool kernel, Word n)
    {
        auto &w = cache[token % sets];
        bool miss = token != w.mru && token != w.lru;
        if (token != w.mru) {
            w.lru = w.mru;
            w.mru = token;
        }
        if (kernel) {
            k_fetch++;
            k_miss += miss;
            k_insn += n;
        } else {
            u_fetch++;
            u_miss += miss;
            u_insn += n;
        }
    }

    void report()
    {
        std::cout << k_fetch << ' ' << k_miss << ' ' << k_insn << ' '
                  << u_fetch << ' ' << u_miss << ' ' << u_insn << ' ' << i_insn << '\n';
        k_fetch = k_miss = k_insn = u_fetch = u_miss = u_insn = i_insn = 0;
    }
};

static Word decode(const unsigned char *p)
{
    return Word(p[0]) | Word(p[1]) << 8 | Word(p[2]) << 16 | Word(p[3]) << 24;
}

int main(int argc, char **argv)
try {
    if (argc != 3)
        throw std::runtime_error("expected two trace files");
    std::vector<unsigned char> moved((limit - ram) / 4);
    Word pc, bytes;
    while (std::cin >> pc >> bytes) {
        if (pc < ram || pc >= limit || !bytes || bytes > limit - pc || ((pc | bytes) & 3))
            throw std::runtime_error("invalid section");
        for (Word i = 0; i < bytes; i += 4) {
            if (moved[(pc - ram + i) / 4]++)
                throw std::runtime_error("overlapping sections");
        }
    }
    if (!std::cin.eof())
        throw std::runtime_error("bad range list");

    Model reference, candidate;
    for (int file = 1; file < argc; ++file) {
        gzFile f = gzopen(argv[file], "rb");
        unsigned char buf[65536];
        if (!f || gzread(f, buf, 4) != 4 || std::string((char *)buf, 4) != "RLX1")
            throw std::runtime_error("bad trace header");
        for (;;) {
            int len = gzread(f, buf, sizeof(buf));
            if (len < 0 || len % 8)
                throw std::runtime_error("truncated trace");
            if (!len)
                break;
            for (int pos = 0; pos < len; pos += 8) {
                Word code = decode(buf + pos), token = decode(buf + pos + 4);
                Word addr = code & ~3u, n = (code & 3) + 1;
                bool kernel = addr >= ram;
                if (!token || (addr & 15) + 4 * n > 16)
                    throw std::runtime_error("invalid line run");
                reference.fetch(token, kernel, n);
                if (!kernel || addr >= limit) {
                    candidate.fetch(token, kernel, n);
                    continue;
                }
                // A section can begin or end inside a cache line.
                Word start = (addr - ram) / 4;
                for (Word i = 0; i < n; ) {
                    bool bypass = moved[start + i];
                    Word j = i + 1;
                    while (j < n && moved[start + j] == bypass)
                        ++j;
                    if (bypass)
                        candidate.i_insn += j - i;
                    else
                        candidate.fetch(token, true, j - i);
                    i = j;
                }
            }
        }
        if (gzclose(f) != Z_OK)
            throw std::runtime_error("incomplete gzip stream");
        reference.report();
        candidate.report();
    }
} catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
}
