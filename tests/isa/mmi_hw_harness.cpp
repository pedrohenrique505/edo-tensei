#include "ps2_runtime.h"
#include "ps2_runtime_macros.h"
#include <cinttypes>
#include <cstdio>

struct EncodingHandler
{
    uint32_t raw;
    void (*run)(uint8_t *, R5900Context *, PS2Runtime *);
};

#include "encodings.inc"

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    FILE *in = std::fopen(argv[1], "r");
    FILE *out = std::fopen(argv[2], "w");
    if (!in || !out)
        return 2;
    size_t encoding;
    uint64_t v[8];
    while (std::fscanf(in, "%zu", &encoding) == 1)
    {
        for (uint64_t &value : v)
            if (std::fscanf(in, "%" SCNx64, &value) != 1)
                return 2;
        R5900Context ctx{};
        ctx.r[2] = _mm_set_epi64x(static_cast<int64_t>(v[1]), static_cast<int64_t>(v[0]));
        ctx.r[3] = _mm_set_epi64x(static_cast<int64_t>(v[3]), static_cast<int64_t>(v[2]));
        ctx.hi = v[4];
        ctx.hi1 = v[5];
        ctx.lo = v[6];
        ctx.lo1 = v[7];
        kEncodings[encoding].run(nullptr, &ctx, nullptr);
        std::fprintf(out, "%016" PRIx64 " %016" PRIx64 " %016" PRIx64 " %016" PRIx64 " %016" PRIx64 " %016" PRIx64 "\n",
                     static_cast<uint64_t>(_mm_extract_epi64(ctx.r[1], 0)), static_cast<uint64_t>(_mm_extract_epi64(ctx.r[1], 1)),
                     ctx.hi, ctx.hi1, ctx.lo, ctx.lo1);
    }
    std::fclose(out);
    return 0;
}
