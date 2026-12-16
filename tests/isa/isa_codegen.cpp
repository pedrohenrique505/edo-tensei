#include "ps2recomp/code_generator.h"
#include "ps2recomp/ps2_recompiler.h"
#include "ps2recomp/r5900_decoder.h"
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>
int main(int argc, char **argv)
{
    if (argc != 3)
    {
        std::fprintf(stderr, "uso: isa_codegen <encodings.txt> <saida.inc>\n");
        return 2;
    }
    std::ifstream in(argv[1]);
    std::ofstream out(argv[2]);
    ps2recomp::R5900Decoder decoder;
    ps2recomp::CodeGenerator generator({}, {});
    generator.setEmitInstructionComments(false);
    std::vector<uint32_t> raws;
    std::string token;
    while (in >> token)
        raws.push_back(static_cast<uint32_t>(std::stoul(token, nullptr, 16)));
    for (size_t i = 0; i < raws.size(); ++i)
    {
        auto inst = decoder.decodeInstruction(0x100000u, raws[i], false);
        out << "static void encoding_" << i << "(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)\n{\n"
            << "    (void)rdram; (void)runtime;\n    " << generator.translateInstruction(inst) << "\n}\n";
    }
    out << "static const EncodingHandler kEncodings[] = {\n";
    for (size_t i = 0; i < raws.size(); ++i)
        out << "    {0x" << std::hex << raws[i] << std::dec << "u, encoding_" << i << "},\n";
    out << "};\n";
    return 0;
}

namespace ps2recomp
{
    StubTarget PS2Recompiler::resolveStubTarget(const std::string &)
    {
        return StubTarget{};
    }
}
