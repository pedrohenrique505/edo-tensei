#include "vu1_recompiled.cpp"

#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <sys/wait.h>
#include <unistd.h>
#include <xmmintrin.h>

namespace fs = std::filesystem;

namespace {

constexpr uint32_t kSize = 16384u;

std::vector<uint8_t> readFile(const fs::path &path) {
    std::ifstream in(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), {}};
}

int compare(const fs::path &input, const std::string &capturePrefix) {
    const std::string stem = input.stem().string();
    const std::vector<uint8_t> raw = readFile(input);
    std::vector<uint8_t> code = readFile(input.parent_path() / (stem.substr(0, 16) + ".bin"));
    if (raw.size() != sizeof(VU1State) + kSize || code.size() != kSize) return 3;
    VU1State start;
    std::memcpy(&start, raw.data(), sizeof(start));
    const std::vector<uint8_t> startData(raw.begin() + sizeof(start), raw.end());

    std::vector<uint8_t> vram(4u * 1024u * 1024u);
    GS gs;
    gs.init(vram.data(), vram.size());

    auto interpreter = std::make_unique<VU1Interpreter>();
    interpreter->state() = start;
    std::vector<uint8_t> expectedData = startData;
    setenv("PS2X_VU_CAPTURE", capturePrefix.c_str(), 1);
    interpreter->resume(code.data(), kSize, expectedData.data(), kSize, gs, nullptr, start.top, start.itop, 1000000u);
    const VU1State &expected = interpreter->state();
    uint64_t expectedHash = 14695981039346656037ull, expectedBytes = 0u;
    const std::vector<uint8_t> capture = readFile(capturePrefix + "-0.vu");
    if (capture.size() > 16u) {
        std::memcpy(&expectedHash, capture.data() + capture.size() - 16u, 8u);
        std::memcpy(&expectedBytes, capture.data() + capture.size() - 8u, 8u);
    }
    fs::remove(capturePrefix + "-0.vu");

    VU1State got = start;
    std::vector<uint8_t> gotData = startData;
    uint64_t gotHash = 14695981039346656037ull, gotBytes = 0u;
    const unsigned csr = _mm_getcsr();
    _mm_setcsr((csr & ~0x6000u) | 0xE040u);
    const bool ran = edoVu1NativeExecute(std::stoull(stem.substr(0, 16), nullptr, 16), got, gotData.data(), kSize,
                                         gs, nullptr, &gotHash, &gotBytes, true);
    _mm_setcsr(csr);
    if (!ran) {
        std::printf("%s: sem rotina nativa\n", stem.c_str());
        return 2;
    }

    std::string diff;
    const auto values = [](const void *a, const void *b) {
        uint32_t x, y;
        std::memcpy(&x, a, 4);
        std::memcpy(&y, b, 4);
        char text[40];
        std::snprintf(text, sizeof(text), "=%08x/%08x", x, y);
        return std::string(text);
    };
    for (int r = 0; r < 32; ++r)
        for (int c = 0; c < 4; ++c)
            if (std::memcmp(&got.vf[r][c], &expected.vf[r][c], 4))
                diff += " vf" + std::to_string(r) + "xyzw"[c] + values(&got.vf[r][c], &expected.vf[r][c]);
    for (int r = 0; r < 16; ++r)
        if (int16_t(got.vi[r]) != int16_t(expected.vi[r])) diff += " vi" + std::to_string(r);
    for (int c = 0; c < 4; ++c)
        if (std::memcmp(&got.acc[c], &expected.acc[c], 4)) diff += std::string(" acc") + "xyzw"[c] + values(&got.acc[c], &expected.acc[c]);
    if (std::memcmp(&got.q, &expected.q, 4)) diff += " q";
    if (std::memcmp(&got.p, &expected.p, 4)) diff += " p";
    if (std::memcmp(&got.i, &expected.i, 4)) diff += " i";
    if (got.pc != expected.pc) diff += " pc";
    for (uint32_t i = 0; i < kSize; i += 4u)
        if (std::memcmp(&gotData[i], &expectedData[i], 4)) {
            diff += " data[" + std::to_string(i / 16u) + "xyzw"[(i / 4u) & 3u] + "]" + values(&gotData[i], &expectedData[i]);
            break;
        }
    if (gotHash != expectedHash || gotBytes != expectedBytes)
        diff += " gif(" + std::to_string(gotBytes) + " vs " + std::to_string(expectedBytes) + " bytes)";
    if (diff.empty()) return 0;
    std::printf("%s: difere em%s\n", stem.c_str(), diff.c_str());
    return 1;
}

} // namespace

int main(int argc, char **argv) {
    if (argc != 2) {
        std::fprintf(stderr, "uso: edo-vu1-check DIR_DAS_CAPTURAS\n");
        return 2;
    }
    unsetenv("PS2X_VU1_FAST");
    const std::string prefix = (fs::temp_directory_path() / ("edo-vu1-" + std::to_string(getpid()))).string();
    int counts[4]{};
    for (const auto &entry : fs::directory_iterator(argv[1])) {
        if (entry.path().extension() != ".in") continue;
        std::fflush(stdout);
        const pid_t pid = fork();
        if (pid == 0) {
            const int rc = compare(entry.path(), prefix);
            std::fflush(stdout);
            _exit(rc);
        }
        int status = 0;
        waitpid(pid, &status, 0);
        ++counts[WIFEXITED(status) && WEXITSTATUS(status) < 3 ? WEXITSTATUS(status) : 3];
    }
    std::printf("vu1-check: %d iguais, %d divergentes, %d sem rotina, %d erros\n", counts[0], counts[1], counts[2], counts[3]);
    return counts[0] > 0 && !counts[1] && !counts[2] && !counts[3] ? 0 : 1;
}
