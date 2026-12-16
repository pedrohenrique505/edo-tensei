#include "ps2_runtime.h"
#include "ps2_runtime_macros.h"
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

struct EncodingHandler
{
    uint32_t raw;
    void (*run)(uint8_t *, R5900Context *, PS2Runtime *);
};

#include "encodings.inc"

[[noreturn]] static void specialAddressReached()
{
    std::fprintf(stderr, "acesso a endereco especial no harness\n");
    std::abort();
}

uint8_t PS2Runtime::Load8(uint8_t *, R5900Context *, uint32_t) { specialAddressReached(); }
uint16_t PS2Runtime::Load16(uint8_t *, R5900Context *, uint32_t) { specialAddressReached(); }
uint32_t PS2Runtime::Load32(uint8_t *, R5900Context *, uint32_t) { specialAddressReached(); }
uint64_t PS2Runtime::Load64(uint8_t *, R5900Context *, uint32_t) { specialAddressReached(); }
__m128i PS2Runtime::Load128(uint8_t *, R5900Context *, uint32_t) { specialAddressReached(); }
void PS2Runtime::Store8(uint8_t *, R5900Context *, uint32_t, uint8_t) { specialAddressReached(); }
void PS2Runtime::Store16(uint8_t *, R5900Context *, uint32_t, uint16_t) { specialAddressReached(); }
void PS2Runtime::Store32(uint8_t *, R5900Context *, uint32_t, uint32_t) { specialAddressReached(); }
void PS2Runtime::Store64(uint8_t *, R5900Context *, uint32_t, uint64_t) { specialAddressReached(); }
void PS2Runtime::Store128(uint8_t *, R5900Context *, uint32_t, __m128i) { specialAddressReached(); }

constexpr uint32_t kWindowBase = 0x20000;
constexpr uint32_t kWindowSize = 64;
constexpr int kTrackedRegisters = 6;

static uint64_t parseHex64(const std::string &text)
{
    return std::strtoull(text.c_str(), nullptr, 16);
}

int main(int argc, char **argv)
{
    if (argc != 3)
    {
        std::fprintf(stderr, "uso: harness <casos.txt> <resultado.txt>\n");
        return 2;
    }
    std::ifstream in(argv[1]);
    FILE *out = std::fopen(argv[2], "w");
    uint8_t *rdram = static_cast<uint8_t *>(std::calloc(PS2_RAM_SIZE, 1));
    std::string line;
    while (std::getline(in, line))
    {
        std::istringstream fields(line);
        std::string token;
        fields >> token;
        const size_t encoding = std::strtoull(token.c_str(), nullptr, 10);
        R5900Context ctx{};
        for (int reg = 1; reg < kTrackedRegisters; ++reg)
        {
            fields >> token;
            ctx.r[reg] = _mm_set_epi64x(0, static_cast<int64_t>(parseHex64(token)));
        }
        fields >> token;
        ctx.hi = parseHex64(token);
        fields >> token;
        ctx.lo = parseHex64(token);
        fields >> token;
        std::memset(rdram + kWindowBase, 0, kWindowSize);
        if (token != "-")
            for (uint32_t i = 0; i < kWindowSize; ++i)
                rdram[kWindowBase + i] = static_cast<uint8_t>(std::strtoul(token.substr(i * 2, 2).c_str(), nullptr, 16));
        kEncodings[encoding].run(rdram, &ctx, nullptr);
        std::fprintf(out, "%zu", encoding);
        for (int reg = 0; reg < kTrackedRegisters; ++reg)
            std::fprintf(out, " %016" PRIx64, static_cast<uint64_t>(GPR_U64((&ctx), reg)));
        std::fprintf(out, " %016" PRIx64 " %016" PRIx64 " ", static_cast<uint64_t>(ctx.hi), static_cast<uint64_t>(ctx.lo));
        for (uint32_t i = 0; i < kWindowSize; ++i)
            std::fprintf(out, "%02x", rdram[kWindowBase + i]);
        std::fprintf(out, "\n");
    }
    std::fclose(out);
    return 0;
}
