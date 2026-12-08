#pragma once
// Sink paraLLEl-GS (Vulkan): espelha ou apresenta o fluxo GIF pós-arbitragem.
// Ativado com EDO_GS_BACKEND=gpu-shadow ou EDO_GS_BACKEND=gpu-present
// em build com -DEDO_ENABLE_PARALLEL_GS=ON.
#include "runtime/gs/gs_frontend.h"
#include <cstdint>
#include <vector>

class PS2Runtime;

namespace edo_parallel_gs
{
struct VramTexInfo
{
    uint64_t hash = 0;
    uint16_t width = 0;
    uint16_t height = 0;
    uint8_t psm = 0;
};

bool installIfRequested(PS2Runtime &runtime);
bool saveLatestFramePPM(const char *path);
void setTextureHashTracking(bool enabled);
void setPreservePresentationAlpha(bool enabled);
VramTexInfo lookupVramTexInfo(uint32_t tbp0);
} // namespace edo_parallel_gs
