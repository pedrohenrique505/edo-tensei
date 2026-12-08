// Game overrides de Naruto Shippuden: Ultimate Ninja 5 (SLES_556.05, PAL v1.00).
//
// Convenção dos handlers: ctx->pc = $ra ANTES de chamar qualquer HLE do runtime,
// como fazem os stubs gerados pelo ps2_recomp.

#include "game_overrides.h"
#include "battle_debugger.h"
#include "edo_hd_assets.h"
#ifdef EDO_HAS_PARALLEL_GS
#include "edo_parallel_gs.h"
#endif
#include "ps2_runtime.h"
#include "ps2_runtime_macros.h"
#include "ps2_iop_transport.h"
#include "ps2_runtime_calls.h"
#include "ps2_stubs.h"
#include "Stubs/CD.h"
#include "ps2_syscalls.h"
#include "runtime/ee_scheduler.h"
#include "runtime/ps2_memory.h"
#include "ps2_recompiled_functions.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <mutex>
#include <optional>
#include <sys/prctl.h>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#ifdef EDO_HAS_CTORS
extern void edoRegisterCtorFunctions(PS2Runtime &runtime);
#endif

extern std::atomic<bool> g_edoDiagBattleActive;
extern "C" void ps2_runtime_set_presentation_mode(int mode);
extern "C" int ps2_runtime_get_aspect_setting();
extern "C" void ps2_runtime_set_hd_override(const char *path, int mode,
                                            uint8_t fadeR, uint8_t fadeG, uint8_t fadeB, uint8_t fadeA);
extern "C" bool ps2_runtime_save_rgba_png(const char *path, int width, int height, const uint8_t *rgba);

struct EdoOverlayEntry
{
    uint32_t address;
    PS2Runtime::RecompiledFunction fn;
};

#ifdef EDO_HAS_OVL_BTL
extern const EdoOverlayEntry *edoOverlayEntries_btl(size_t *outCount);
#endif
#ifdef EDO_HAS_OVL_ADV
extern const EdoOverlayEntry *edoOverlayEntries_adv(size_t *outCount);
#endif
#ifdef EDO_HAS_OVL_ETC
extern const EdoOverlayEntry *edoOverlayEntries_etc(size_t *outCount);
#endif

namespace
{
    constexpr uint32_t kEntry = 0x00100008u;
    constexpr uint32_t kElfCrc32 = 0x49444F1Eu;

    // Controle de widescreen 16:9 Hor+ e modo de apresentação por cena.
    // Modos devem coincidir com EdoPresentationMode em ps2_runtime.cpp:
    //   1 = Full16x9, 2 = PillarboxBlack4x3.
    constexpr int kPresFull16x9 = 1;
    constexpr int kPresPillarboxBlack4x3 = 2;
    constexpr float kWidescreenXScale = 0.75f; // (4/3) / (16/9)

    std::atomic<uint32_t> g_activeOverlayId{0u};

    bool isWidescreenEnabled()
    {
        static const bool enabled = [] {
            const char *ws = std::getenv("EDO_WIDESCREEN");
            if (ws && *ws && *ws == '0')
            {
                return false;
            }
            // EDO_ASPECT=4:3 (1) ou native (3) desativa o Hor+ 16:9.
            const int aspect = ps2_runtime_get_aspect_setting();
            if (aspect == 1 || aspect == 3)
            {
                return false;
            }
            return true;
        }();
        return enabled;
    }

    bool isFmvPlaying(const uint8_t *rdram)
    {
        if (!rdram)
        {
            return false;
        }
        uint32_t ctrl = 0u;
        uint32_t mp = 0u;
        if (const uint8_t *p = getConstMemPtr(rdram, 0x617B3Cu))
        {
            std::memcpy(&ctrl, p, sizeof(ctrl));
        }
        if (const uint8_t *p = getConstMemPtr(rdram, 0x617B14u))
        {
            std::memcpy(&mp, p, sizeof(mp));
        }
        return ctrl != 0u || mp != 0u;
    }

    bool isMainMenuActive(const uint8_t *rdram)
    {
        if (!rdram)
        {
            return false;
        }
        uint32_t menuObj = 0u;
        if (const uint8_t *p = getConstMemPtr(rdram, 0x617D10u))
        {
            std::memcpy(&menuObj, p, sizeof(menuObj));
        }
        return menuObj != 0u;
    }

    bool isWidescreenActive(const uint8_t *rdram)
    {
        return isWidescreenEnabled() && !isFmvPlaying(rdram);
    }

    int32_t readGameState(const uint8_t *rdram)
    {
        if (!rdram)
        {
            return 0;
        }
        uint32_t statePtr = 0u;
        if (const uint8_t *p = getConstMemPtr(rdram, 0x617EF0u - 0x230u))
        {
            std::memcpy(&statePtr, p, sizeof(statePtr));
        }
        if (statePtr == 0u)
        {
            return 0;
        }
        int32_t state = 0;
        if (const uint8_t *p = getConstMemPtr(rdram, statePtr))
        {
            std::memcpy(&state, p, sizeof(state));
        }
        return state;
    }

    bool isTitleScreenActive(const uint8_t *rdram)
    {
        if (!rdram)
        {
            return false;
        }
        uint32_t titleObj = 0u;
        if (const uint8_t *p = getConstMemPtr(rdram, 0x617CC4u))
        {
            std::memcpy(&titleObj, p, sizeof(titleObj));
        }
        return titleObj != 0u;
    }

    bool isLanguageScreenActive(const uint8_t *rdram)
    {
        if (!rdram)
        {
            return false;
        }
        uint32_t langObj = 0u;
        if (const uint8_t *p = getConstMemPtr(rdram, 0x617EF0u - 0x210u))
        {
            std::memcpy(&langObj, p, sizeof(langObj));
        }
        return langObj != 0u;
    }

    bool isGameplayScene(const uint8_t *rdram)
    {
        if (!isWidescreenActive(rdram) || isMainMenuActive(rdram))
        {
            return false;
        }
        const uint32_t ovl = g_activeOverlayId.load(std::memory_order_relaxed);
        // 1 = BTL.BIN (lutas), 2 = ADV.BIN (modo aventura + cutscenes in-engine).
        return ovl == 1u || ovl == 2u;
    }

    struct HdFrameState
    {
        edo_hd::ScreenId activeScreen = edo_hd::ScreenId::None;
        edo_hd::ScreenId lastScreen = edo_hd::ScreenId::None;
        int screenFrames = 0;
        const edo_hd::AssetOverride *screenOverride = nullptr;
        const edo_hd::AssetOverride *hashOverride = nullptr;
        bool bgSuppressedThisFrame = false;
        int splashStep = -1;
        bool hasFade = false;
        uint8_t fadeR = 0;
        uint8_t fadeG = 0;
        uint8_t fadeB = 0;
        uint8_t fadeA = 0;
    };
    HdFrameState g_hdFrame{};

    edo_hd::ScreenId detectHdScreenId(const uint8_t *rdram)
    {
        if (!rdram || isFmvPlaying(rdram) || isMainMenuActive(rdram))
        {
            return edo_hd::ScreenId::None;
        }
        const uint32_t ovl = g_activeOverlayId.load(std::memory_order_relaxed);
        if (ovl == 1u || ovl == 2u)
        {
            return edo_hd::ScreenId::None;
        }
        const int32_t gs = readGameState(rdram);
        if (gs == 3 && isTitleScreenActive(rdram))
        {
            return edo_hd::ScreenId::Title;
        }
        if (gs == 2)
        {
            return edo_hd::ScreenId::IntroLogo;
        }
        // langObj (0x617EF0 - 0x210) só representa a tela de idioma antes do gameState >= 2.
        if (gs < 2 && isLanguageScreenActive(rdram))
        {
            return edo_hd::ScreenId::Language;
        }
        return edo_hd::ScreenId::None;
    }

    void refreshHdScreenState(const uint8_t *rdram)
    {
        auto &reg = edo_hd::AssetRegistry::instance();
        g_hdFrame.activeScreen = detectHdScreenId(rdram);
        if (reg.hasAnyAssets() && g_hdFrame.activeScreen != edo_hd::ScreenId::None)
        {
            g_hdFrame.screenOverride = reg.findByScreen(g_hdFrame.activeScreen, g_hdFrame.splashStep);
        }
        else
        {
            g_hdFrame.screenOverride = nullptr;
        }
    }

    void commitHdFrameState(const uint8_t *rdram)
    {
        refreshHdScreenState(rdram);
        if (g_hdFrame.activeScreen != g_hdFrame.lastScreen)
        {
            g_hdFrame.lastScreen = g_hdFrame.activeScreen;
            g_hdFrame.screenFrames = 0;
        }
        else if (g_hdFrame.activeScreen != edo_hd::ScreenId::None)
        {
            ++g_hdFrame.screenFrames;
        }

#ifdef EDO_HAS_PARALLEL_GS
        auto &hdReg = edo_hd::AssetRegistry::instance();
        if (hdReg.isDumpEnabled() && g_hdFrame.activeScreen != edo_hd::ScreenId::None &&
            g_hdFrame.screenFrames == 45)
        {
            std::string key = edo_hd::screenIdName(g_hdFrame.activeScreen);
            if (g_hdFrame.activeScreen == edo_hd::ScreenId::IntroLogo && g_hdFrame.splashStep >= 0)
            {
                key += "_" + std::to_string(g_hdFrame.splashStep);
            }
            if (hdReg.claimScreenDump(key))
            {
                std::vector<uint8_t> rgba;
                uint32_t w = 0, h = 0;
                if (edo_parallel_gs::copyLatestFrameRgba(rgba, w, h))
                {
                    const auto outPath = hdReg.dumpDir() / ("screen_" + key + ".png");
                    if (ps2_runtime_save_rgba_png(outPath.string().c_str(),
                                                  static_cast<int>(w), static_cast<int>(h), rgba.data()))
                    {
                        std::fprintf(stderr, "[edo:hd] dump tela salvo: %s (%ux%u)\n",
                                     outPath.string().c_str(), w, h);
                        std::fflush(stderr);
                    }
                }
            }
        }
#endif
        const edo_hd::AssetOverride *active =
            g_hdFrame.hashOverride ? g_hdFrame.hashOverride : g_hdFrame.screenOverride;
        if (active && g_hdFrame.bgSuppressedThisFrame && isWidescreenActive(rdram))
        {
#ifdef EDO_HAS_PARALLEL_GS
            edo_parallel_gs::setPreservePresentationAlpha(active->mode == edo_hd::LayerMode::Underlay);
#endif
            ps2_runtime_set_hd_override(
                active->path.c_str(),
                static_cast<int>(active->mode),
                g_hdFrame.hasFade ? g_hdFrame.fadeR : 0u,
                g_hdFrame.hasFade ? g_hdFrame.fadeG : 0u,
                g_hdFrame.hasFade ? g_hdFrame.fadeB : 0u,
                g_hdFrame.hasFade ? g_hdFrame.fadeA : 0u);
        }
        else
        {
#ifdef EDO_HAS_PARALLEL_GS
            edo_parallel_gs::setPreservePresentationAlpha(false);
#endif
            ps2_runtime_set_hd_override(nullptr, 0, 0, 0, 0, 0);
        }
        g_hdFrame.hashOverride = nullptr;
        g_hdFrame.bgSuppressedThisFrame = false;
        g_hdFrame.hasFade = false;
        g_hdFrame.fadeR = g_hdFrame.fadeG = g_hdFrame.fadeB = g_hdFrame.fadeA = 0u;
    }

    void updatePresentationMode(const uint8_t *rdram)
    {
        ps2_runtime_set_presentation_mode(
            isWidescreenActive(rdram) ? kPresFull16x9 : kPresPillarboxBlack4x3);
        refreshHdScreenState(rdram);
    }

    void compressMat4ColumnX(uint8_t *rdram, uint32_t matAddr, float scaleX, float centerX)
    {
        uint8_t *p = getMemPtr(rdram, matAddr);
        if (!p)
        {
            return;
        }
        float m[16];
        std::memcpy(m, p, sizeof(m));
        const float bias = (1.0f - scaleX) * centerX;
        for (int col = 0; col < 4; ++col)
        {
            m[col * 4 + 0] = scaleX * m[col * 4 + 0] + bias * m[col * 4 + 3];
        }
        std::memcpy(p, m, sizeof(m));
    }

    void scaleMat4RowY(uint8_t *rdram, uint32_t matAddr, float scaleY, float centerY)
    {
        uint8_t *p = getMemPtr(rdram, matAddr);
        if (!p)
        {
            return;
        }
        float m[16];
        std::memcpy(m, p, sizeof(m));
        const float bias = (1.0f - scaleY) * centerY;
        for (int col = 0; col < 4; ++col)
        {
            m[col * 4 + 1] = scaleY * m[col * 4 + 1] + bias * m[col * 4 + 3];
        }
        std::memcpy(p, m, sizeof(m));
    }

    // 0x0010DD00: renderCam_buildProjection(cam, viewMat, optionalParentMat).
    // Aplica widescreen 16:9 Hor+ comprimindo a coluna X das matrizes de projeção:
    //   cam+0x40  (mundo->tela, centro cam+0x26C)
    //   cam+0x140 (vista->tela, centro cam+0x26C)
    //   cam+0xC0  (mundo->clip NDC, centro 0)
    //   cam+0x100 (mundo->2D virtual 512px, centro cam+0x28C / 2)
    // Na tela de título (gameState == 3), a arte é um plano 3D CCS 4:3; ampliamos Y por 4/3
    // (Vert-/ZoomCover) para preencher 16:9 sem emendas laterais e mantendo proporção 1:1.
    void renderCamBuildProjection_0010dd00(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        const uint32_t cam = getRegU32(ctx, 4);
        FUN_0010dd00_0x10dd00(rdram, ctx, runtime);
        updatePresentationMode(rdram);
        if (cam == 0u || !isWidescreenActive(rdram))
        {
            return;
        }
        if (!isGameplayScene(rdram) && readGameState(rdram) == 3)
        {
            if (g_hdFrame.activeScreen == edo_hd::ScreenId::Title && g_hdFrame.screenOverride != nullptr)
            {
                // Quando há override 16:9 HD (title_bg.png), ocultamos o plano 3D CCS 4:3
                // projetando-o fora do scissor GS sem alterar W (evita NaN/div-by-0),
                // mantendo o logo e os botões 2D renderizados normalmente em 1:1 por cima.
                compressMat4ColumnX(rdram, cam + 0x40u, 0.0f, -10000.0f);
                scaleMat4RowY(rdram, cam + 0x40u, 0.0f, -10000.0f);
                compressMat4ColumnX(rdram, cam + 0x140u, 0.0f, -10000.0f);
                scaleMat4RowY(rdram, cam + 0x140u, 0.0f, -10000.0f);
                compressMat4ColumnX(rdram, cam + 0xC0u, 0.0f, -10.0f);
                scaleMat4RowY(rdram, cam + 0xC0u, 0.0f, -10.0f);
                compressMat4ColumnX(rdram, cam + 0x100u, 0.0f, -10000.0f);
                scaleMat4RowY(rdram, cam + 0x100u, 0.0f, -10000.0f);
                g_hdFrame.bgSuppressedThisFrame = true;
                return;
            }
            float cy = 2048.0f;
            float h2d = 384.0f;
            if (const uint8_t *p = getConstMemPtr(rdram, cam + 0x270u))
            {
                std::memcpy(&cy, p, sizeof(cy));
            }
            if (const uint8_t *p = getConstMemPtr(rdram, cam + 0x290u))
            {
                std::memcpy(&h2d, p, sizeof(h2d));
            }
            constexpr float kZoomY = 1.0f / kWidescreenXScale; // 4/3
            scaleMat4RowY(rdram, cam + 0x40u, kZoomY, cy);
            scaleMat4RowY(rdram, cam + 0x140u, kZoomY, cy);
            scaleMat4RowY(rdram, cam + 0xC0u, kZoomY, 0.0f);
            scaleMat4RowY(rdram, cam + 0x100u, kZoomY, h2d * 0.5f);
            return;
        }
        float cx = 2048.0f;
        float w2d = 512.0f;
        if (const uint8_t *p = getConstMemPtr(rdram, cam + 0x26Cu))
        {
            std::memcpy(&cx, p, sizeof(cx));
        }
        if (const uint8_t *p = getConstMemPtr(rdram, cam + 0x28Cu))
        {
            std::memcpy(&w2d, p, sizeof(w2d));
        }
        compressMat4ColumnX(rdram, cam + 0x40u, kWidescreenXScale, cx);
        compressMat4ColumnX(rdram, cam + 0x140u, kWidescreenXScale, cx);
        compressMat4ColumnX(rdram, cam + 0xC0u, kWidescreenXScale, 0.0f);
        compressMat4ColumnX(rdram, cam + 0x100u, kWidescreenXScale, w2d * 0.5f);
    }

    // 0x0010E530: unproject2DToWorld(cam, outWorld, screen2D, depthZ).
    // Usa cam+0x2A0 como focal isotrópico em X e Y; em Hor+ 16:9 ampliamos dx
    // (offset de 256.0) por 1/0.75 sem alterar cam+0x2A0 (preservando Y).
    void renderCamUnproject_0010e530(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        const uint32_t screen2dAddr = getRegU32(ctx, 6);
        uint8_t *screen2dPtr = (screen2dAddr != 0u && isWidescreenActive(rdram))
                                   ? getMemPtr(rdram, screen2dAddr)
                                   : nullptr;
        float origX = 0.0f;
        if (screen2dPtr)
        {
            std::memcpy(&origX, screen2dPtr, sizeof(origX));
            const float adjX = 256.0f + (origX - 256.0f) / kWidescreenXScale;
            std::memcpy(screen2dPtr, &adjX, sizeof(adjX));
        }
        FUN_0010e530_0x10e530(rdram, ctx, runtime);
        if (screen2dPtr)
        {
            std::memcpy(screen2dPtr, &origX, sizeof(origX));
        }
    }

    bool isHudAnchorEnabled()
    {
        static const bool enabled = [] {
            const char *v = std::getenv("EDO_HUD_ANCHOR");
            return !(v && *v && *v == '0');
        }();
        return enabled;
    }

    struct ActiveRotatedSpriteAnchor
    {
        bool active = false;
        float anchorX = 256.0f;
    };
    thread_local ActiveRotatedSpriteAnchor g_rotatedSpriteAnchor{};

    // Modo de adaptação 2D em 16:9:
    //   None      = mantém tela cheia (fundos fullscreen, fades, barras letterbox)
    //   AnchorX   = comprime X por 0.75 em torno de anchorX (proporção 1:1 sem esticar)
    //   ZoomCover = zoom vertical 4/3 em torno de y=192 mantendo X em 0..512 (Pan & Scan
    //               1:1 para ilustrações 4:3 divididas em tiles, ex. arte da tela de título)
    enum class SpriteWideMode
    {
        None,
        AnchorX,
        ZoomCover,
    };

    SpriteWideMode classifySprite2D(float left, float right, float top, float bottom,
                                    bool gameplay, bool titleScreen, float &outAnchorX)
    {
        const float spanX = right - left;
        const float spanY = bottom - top;

        // Sprites fullscreen horizontais (fundos, fades, flashes, bordas) preenchem 16:9.
        if (spanX >= 440.0f)
        {
            return SpriteWideMode::None;
        }

        // Tiles de fundo de 256px (ou metades da tela encostadas em 0/256/512) com altura
        // grande: na tela de título aplicamos ZoomCover (preenche 16:9 mantendo proporção
        // 1:1 dos rostos); nos demais menus mantemos cobrindo 16:9 (pergaminho/céu).
        const bool isBgTileX = (spanX >= 220.0f && spanX <= 290.0f) &&
                               (left <= 4.0f || right >= 508.0f || std::fabs(left - 256.0f) <= 4.0f);
        const bool isBgTileY = (spanY >= 180.0f);
        if (!gameplay && isBgTileX && isBgTileY)
        {
            return titleScreen ? SpriteWideMode::ZoomCover : SpriteWideMode::None;
        }

        // Na tela de título, ilustrações grandes que encostam na borda esquerda/direita
        // também usam ZoomCover para não criar emenda com o fundo.
        if (titleScreen && spanY >= 240.0f && (left <= 8.0f || right >= 504.0f))
        {
            return SpriteWideMode::ZoomCover;
        }

        // Em gameplay (BTL/ADV), ancora HUD nas bordas esquerda/direita ou centro.
        if (gameplay)
        {
            if (right <= 248.0f)
            {
                outAnchorX = 0.0f;
                return SpriteWideMode::AnchorX;
            }
            if (left >= 264.0f)
            {
                outAnchorX = 512.0f;
                return SpriteWideMode::AnchorX;
            }
            outAnchorX = 256.0f;
            return SpriteWideMode::AnchorX;
        }

        // Em menus, ilustrações coladas na borda direita/esquerda (ex: Naruto na tela de
        // idioma) ancoram na respectiva borda para não expor corte vertical no meio da tela;
        // todos os demais sprites 2D ancoram no centro (256) para alinhar com 3D CCS.
        if (spanY >= 180.0f && left <= 2.0f && right < 380.0f)
        {
            outAnchorX = 0.0f;
            return SpriteWideMode::AnchorX;
        }
        if (spanY >= 180.0f && right >= 510.0f && left > 132.0f)
        {
            outAnchorX = 512.0f;
            return SpriteWideMode::AnchorX;
        }

        outAnchorX = 256.0f;
        return SpriteWideMode::AnchorX;
    }

    // 0x0010F1B0: projeta vértice 2D virtual (512x384) -> GS XYZ2 12.4 via cam+0x1C0.
    // Quando chamado durante um sprite rotacionado (flags & 2) em cena 16:9,
    // comprime o X pós-rotação em torno da âncora para evitar cisalhamento.
    void projectSpriteVertex_0010f1b0(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        if (g_rotatedSpriteAnchor.active)
        {
            const uint32_t inAddr = getRegU32(ctx, 6);
            if (uint8_t *inPtr = getMemPtr(rdram, inAddr))
            {
                float origX = 0.0f;
                std::memcpy(&origX, inPtr, sizeof(origX));
                const float adjX = g_rotatedSpriteAnchor.anchorX +
                                   (origX - g_rotatedSpriteAnchor.anchorX) * kWidescreenXScale;
                std::memcpy(inPtr, &adjX, sizeof(adjX));
                FUN_0010f1b0_0x10f1b0(rdram, ctx, runtime);
                std::memcpy(inPtr, &origX, sizeof(origX));
                return;
            }
        }
        FUN_0010f1b0_0x10f1b0(rdram, ctx, runtime);
    }

    // 0x001D14D0: emissor central de sprites 2D (HUD de batalha/aventura).
    // Em 16:9 Hor+, comprime a largura dos sprites por 0.75 (proporção 1:1 sem esticar)
    // e ancora elementos à esquerda, centro ou direita, preservando fades fullscreen.
    void emitSprite2D_001d14d0(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        const uint32_t spriteAddr = getRegU32(ctx, 4);
        auto &hdReg = edo_hd::AssetRegistry::instance();
        const bool wsActive = isHudAnchorEnabled() && isWidescreenActive(rdram);
        if (spriteAddr == 0u || (!wsActive && !hdReg.isDumpEnabled() && !hdReg.isLogHashesEnabled()))
        {
            FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);
            return;
        }

        const bool gameplay = isGameplayScene(rdram);
        const bool titleScreen = (!gameplay && readGameState(rdram) == 3);

        uint8_t *spr = getMemPtr(rdram, spriteAddr);
        if (!spr)
        {
            FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);
            return;
        }

        uint32_t flags = 0u;
        float ox = 0.0f, oy = 0.0f, px = 0.0f, py = 0.0f, w = 0.0f, h = 0.0f;
        std::memcpy(&flags, spr + 0x04u, sizeof(flags));
        std::memcpy(&ox, spr + 0x44u, sizeof(ox));
        std::memcpy(&oy, spr + 0x48u, sizeof(oy));
        std::memcpy(&px, spr + 0x50u, sizeof(px));
        std::memcpy(&py, spr + 0x54u, sizeof(py));
        std::memcpy(&w, spr + 0x58u, sizeof(w));
        std::memcpy(&h, spr + 0x5Cu, sizeof(h));

        if ((flags & 0x2u) != 0u)
        {
            // Sprite rotacionado: calcula âncora aproximada pela caixa envolvente em torno de px
            // e aplica compressão X pós-rotação em FUN_0010f1b0.
            const float radius = 0.5f * std::max(std::fabs(w), std::fabs(h));
            float anchorX = 256.0f;
            if (classifySprite2D(px - radius, px + radius, py - radius, py + radius,
                                 gameplay, titleScreen, anchorX) == SpriteWideMode::AnchorX)
            {
                const ActiveRotatedSpriteAnchor prev = g_rotatedSpriteAnchor;
                g_rotatedSpriteAnchor = {true, anchorX};
                FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);
                g_rotatedSpriteAnchor = prev;
                return;
            }
            FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);
            return;
        }

        const float x0 = px + ox;
        const float x1 = x0 + w;
        const float y0 = py + oy;
        const float y1 = y0 + h;
        const float left = std::min(x0, x1);
        const float right = std::max(x0, x1);
        const float top = std::min(y0, y1);
        const float bottom = std::max(y0, y1);
        const float spanX = right - left;
        const float spanY = bottom - top;

        // Sistema de override 16:9 HD por hash de textura VRAM ou ID de tela (Issue #13).
        const bool isTextured = (flags & 0x1u) != 0u;
        if (hdReg.hasAnyAssets() || hdReg.isLogHashesEnabled() || hdReg.isDumpEnabled())
        {
            if (isTextured)
            {
                uint64_t tex0 = 0ull;
                std::memcpy(&tex0, spr + 0xD8u, sizeof(tex0));
                const uint32_t tbp0 = static_cast<uint32_t>(tex0 & 0x3FFFu);
#ifdef EDO_HAS_PARALLEL_GS
                const edo_parallel_gs::VramTexInfo texInfo = edo_parallel_gs::lookupVramTexInfo(tbp0);
                if (hdReg.isLogHashesEnabled() && texInfo.hash != 0u && spanX >= 160.0f && spanY >= 120.0f)
                {
                    hdReg.logDiscoveredHash(edo_hd::screenIdName(g_hdFrame.activeScreen),
                                            texInfo.hash, tbp0, texInfo.width, texInfo.height,
                                            left, top, right, bottom);
                }
                if (hdReg.isDumpEnabled() && !gameplay && texInfo.hash != 0u &&
                    spanX >= 96.0f && spanY >= 96.0f && hdReg.claimTextureDump(texInfo.hash))
                {
                    std::vector<uint8_t> rgba;
                    uint32_t tw = 0, th = 0;
                    if (edo_parallel_gs::readTextureRgba(tex0, rgba, tw, th))
                    {
                        char fname[128];
                        std::snprintf(fname, sizeof(fname), "tex_%016llx_%s_%ux%u.png",
                                      static_cast<unsigned long long>(texInfo.hash),
                                      edo_hd::screenIdName(g_hdFrame.activeScreen), tw, th);
                        const auto outPath = hdReg.dumpDir() / fname;
                        if (ps2_runtime_save_rgba_png(outPath.string().c_str(),
                                                      static_cast<int>(tw), static_cast<int>(th), rgba.data()))
                        {
                            std::fprintf(stderr, "[edo:hd] dump tex salvo: %s (tbp0=0x%X rect=%.0f,%.0f-%.0f,%.0f)\n",
                                         outPath.string().c_str(), tbp0, left, top, right, bottom);
                            std::fflush(stderr);
                        }
                    }
                }
                if (wsActive)
                {
                    if (const edo_hd::AssetOverride *hashOv = hdReg.findByHash(texInfo.hash))
                    {
                        g_hdFrame.hashOverride = hashOv;
                        g_hdFrame.bgSuppressedThisFrame = true;
                        return;
                    }
                }
#endif
            }
        }

        if (!wsActive)
        {
            FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);
            return;
        }

        float anchorX = 256.0f;
        const SpriteWideMode mode = classifySprite2D(left, right, top, bottom,
                                                     gameplay, titleScreen, anchorX);

        const bool hdActive = (g_hdFrame.screenOverride != nullptr || g_hdFrame.hashOverride != nullptr);
        if (hdActive)
        {
            // Quads sólidos fullscreen (fades preto/branco): encaminha para o presenter
            // aplicar sobre o composto final (HD BG + UI PS2) sem corromper o canal alpha.
            if (!isTextured && spanX >= 440.0f && spanY >= 320.0f)
            {
                uint32_t r32 = 0u, g32 = 0u, b32 = 0u, a32 = 0u;
                float alphaScale = 1.0f;
                std::memcpy(&r32, spr + 0x90u, sizeof(r32));
                std::memcpy(&g32, spr + 0x94u, sizeof(g32));
                std::memcpy(&b32, spr + 0x98u, sizeof(b32));
                std::memcpy(&a32, spr + 0x9Cu, sizeof(a32));
                std::memcpy(&alphaScale, spr + 0x40u, sizeof(alphaScale));
                const auto toU8 = [](float v) -> uint8_t {
                    const int iv = static_cast<int>(std::lround(v));
                    return static_cast<uint8_t>(std::clamp(iv, 0, 255));
                };
                const uint8_t fa = toU8(static_cast<float>(a32 & 0xFFu) * alphaScale * (255.0f / 128.0f));
                if (fa > 0u)
                {
                    g_hdFrame.hasFade = true;
                    g_hdFrame.fadeR = toU8(static_cast<float>(r32 & 0xFFu) * (255.0f / 128.0f));
                    g_hdFrame.fadeG = toU8(static_cast<float>(g32 & 0xFFu) * (255.0f / 128.0f));
                    g_hdFrame.fadeB = toU8(static_cast<float>(b32 & 0xFFu) * (255.0f / 128.0f));
                    g_hdFrame.fadeA = std::max(g_hdFrame.fadeA, fa);
                }
                return;
            }

            if (g_hdFrame.screenOverride != nullptr && isTextured)
            {
                if (g_hdFrame.activeScreen == edo_hd::ScreenId::Title)
                {
                    if (mode == SpriteWideMode::ZoomCover ||
                        (mode == SpriteWideMode::None && spanX >= 440.0f && spanY >= 320.0f))
                    {
                        g_hdFrame.bgSuppressedThisFrame = true;
                        return;
                    }
                }
                else if (g_hdFrame.activeScreen == edo_hd::ScreenId::Language)
                {
                    const bool isEdgeArt = (spanY >= 180.0f) &&
                                           ((left <= 2.0f && right < 380.0f) || (right >= 510.0f && left > 132.0f));
                    if (mode == SpriteWideMode::None || isEdgeArt)
                    {
                        g_hdFrame.bgSuppressedThisFrame = true;
                        return;
                    }
                }
                else if (g_hdFrame.activeScreen == edo_hd::ScreenId::IntroLogo ||
                         g_hdFrame.activeScreen == edo_hd::ScreenId::Loading)
                {
                    if (mode == SpriteWideMode::None || (spanX >= 220.0f && spanY >= 180.0f))
                    {
                        g_hdFrame.bgSuppressedThisFrame = true;
                        return;
                    }
                }
            }
        }

        if (mode == SpriteWideMode::None)
        {
            FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);
            return;
        }

        if (mode == SpriteWideMode::ZoomCover)
        {
            // Zoom vertical 4/3 em torno do centro Y=192: preserva proporção 1:1
            // enquanto o X ocupa 0..512 (preenchendo os 16:9 sem esticar os rostos).
            constexpr float kZoomY = 1.0f / kWidescreenXScale; // 4/3
            const float newY0 = 192.0f + (y0 - 192.0f) * kZoomY;
            const float newOy = oy * kZoomY;
            const float newPy = newY0 - newOy;
            const float newH = h * kZoomY;

            std::memcpy(spr + 0x48u, &newOy, sizeof(newOy));
            std::memcpy(spr + 0x54u, &newPy, sizeof(newPy));
            std::memcpy(spr + 0x5Cu, &newH, sizeof(newH));

            FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);

            std::memcpy(spr + 0x48u, &oy, sizeof(oy));
            std::memcpy(spr + 0x54u, &py, sizeof(py));
            std::memcpy(spr + 0x5Cu, &h, sizeof(h));
            return;
        }

        const float newX0 = anchorX + (x0 - anchorX) * kWidescreenXScale;
        const float newOx = ox * kWidescreenXScale;
        const float newPx = newX0 - newOx;
        const float newW = w * kWidescreenXScale;

        std::memcpy(spr + 0x44u, &newOx, sizeof(newOx));
        std::memcpy(spr + 0x50u, &newPx, sizeof(newPx));
        std::memcpy(spr + 0x58u, &newW, sizeof(newW));

        FUN_001d14d0_0x1d14d0(rdram, ctx, runtime);

        std::memcpy(spr + 0x44u, &ox, sizeof(ox));
        std::memcpy(spr + 0x50u, &px, sizeof(px));
        std::memcpy(spr + 0x58u, &w, sizeof(w));
    }

    // 0x0015F068: write(fd, buf, len) da libkernel para stdout/stderr -> redireciona para o host.
    void ttyWrite(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        (void)runtime;
        const int32_t fd = static_cast<int32_t>(getRegU32(ctx, 4));
        const uint32_t buf = getRegU32(ctx, 5);
        const int32_t len = static_cast<int32_t>(getRegU32(ctx, 6));

        const uint8_t *host = (fd == 1 || fd == 2) ? getConstMemPtr(rdram, buf) : nullptr;
        if (!host || len < 0)
        {
            setReturnS32(ctx, -1);
        }
        else
        {
            std::fwrite(host, 1, static_cast<size_t>(len), fd == 2 ? stderr : stdout);
            std::fflush(fd == 2 ? stderr : stdout);
            setReturnS32(ctx, len);
        }
        ctx->pc = getRegU32(ctx, 31);
    }

    struct IsoEntry
    {
        uint32_t lsn = 0;
        uint32_t size = 0;
        std::string name;
    };

    const std::unordered_map<std::string, IsoEntry> &isoIndex()
    {
        static const std::unordered_map<std::string, IsoEntry> index = [] {
            std::unordered_map<std::string, IsoEntry> map;
            const char *isoPath = std::getenv("EDO_ISO");
            if (!isoPath || !*isoPath)
            {
                return map;
            }
            std::ifstream f(isoPath, std::ios::binary);
            if (!f)
            {
                return map;
            }
            auto readU32LE = [](const uint8_t *p) -> uint32_t {
                return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
                       (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
            };
            uint8_t pvd[2048]{};
            f.seekg(16LL * 2048LL);
            f.read(reinterpret_cast<char *>(pvd), sizeof(pvd));
            if (f.gcount() != sizeof(pvd) || std::memcmp(pvd + 1, "CD001", 5) != 0)
            {
                return map;
            }
            const uint32_t rootLba = readU32LE(pvd + 156 + 2);
            const uint32_t rootSize = readU32LE(pvd + 156 + 10);

            auto walk = [&](auto &&self, uint32_t lba, uint32_t size, const std::string &prefix) -> void {
                std::vector<uint8_t> buf(size);
                f.seekg(static_cast<std::streamoff>(lba) * 2048LL);
                f.read(reinterpret_cast<char *>(buf.data()), static_cast<std::streamsize>(size));
                size_t i = 0;
                while (i < buf.size())
                {
                    const uint8_t rl = buf[i];
                    if (rl == 0)
                    {
                        i = ((i / 2048u) + 1u) * 2048u;
                        continue;
                    }
                    if (i + 33u > buf.size())
                    {
                        break;
                    }
                    const uint32_t elba = readU32LE(buf.data() + i + 2);
                    const uint32_t esz = readU32LE(buf.data() + i + 10);
                    const uint8_t flags = buf[i + 25];
                    const uint8_t nlen = buf[i + 32];
                    if (i + 33u + nlen <= buf.size() && nlen > 0)
                    {
                        std::string name(reinterpret_cast<const char *>(buf.data() + i + 33), nlen);
                        if (!(nlen == 1 && (name[0] == '\0' || name[0] == '\1')))
                        {
                            for (char &ch : name)
                            {
                                ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
                            }
                            const std::string full = prefix + "/" + name;
                            if (flags & 2u)
                            {
                                self(self, elba, esz, full);
                            }
                            else
                            {
                                IsoEntry e{elba, esz, name};
                                map[full] = e;
                                const auto semi = full.find(';');
                                if (semi != std::string::npos)
                                {
                                    map[full.substr(0, semi)] = e;
                                }
                            }
                        }
                    }
                    i += rl;
                }
            };
            walk(walk, rootLba, rootSize, "");
            std::fprintf(stderr, "[edo] ISO9660 indexado: %zu entradas\n", map.size());
            return map;
        }();
        return index;
    }

    // 0x001733C0: sceCdLayerSearchFile(fp, name, layer).
    // Usa os LSNs reais da ISO9660 quando EDO_ISO está definido, para que o EE e o
    // CRI_ADXI.IRX no IOP leiam exatamente os mesmos setores (em especial DATA.CVM).
    void cdLayerSearchFile(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        const uint32_t fpAddr = getRegU32(ctx, 4);
        const uint32_t pathAddr = getRegU32(ctx, 5);
        const auto &idx = isoIndex();
        if (!idx.empty())
        {
            const uint8_t *p = getConstMemPtr(rdram, pathAddr);
            uint8_t *dst = getMemPtr(rdram, fpAddr);
            if (p && dst)
            {
                std::string raw(reinterpret_cast<const char *>(p), strnlen(reinterpret_cast<const char *>(p), 256));
                std::string norm;
                norm.reserve(raw.size() + 1);
                for (char ch : raw)
                {
                    if (ch == '\\')
                        ch = '/';
                    norm.push_back(static_cast<char>(std::toupper(static_cast<unsigned char>(ch))));
                }
                if (norm.rfind("CDROM0:", 0) == 0)
                    norm.erase(0, 7);
                if (norm.empty() || norm[0] != '/')
                    norm.insert(norm.begin(), '/');
                auto it = idx.find(norm);
                if (it == idx.end())
                {
                    const auto semi = norm.find(';');
                    if (semi != std::string::npos)
                        it = idx.find(norm.substr(0, semi));
                }
                if (it != idx.end())
                {
                    std::memset(dst, 0, 36);
                    std::memcpy(dst + 0, &it->second.lsn, 4);
                    std::memcpy(dst + 4, &it->second.size, 4);
                    const size_t ncopy = std::min<size_t>(it->second.name.size(), 15);
                    std::memcpy(dst + 8, it->second.name.data(), ncopy);
                    // Os arquivos .PSS tem tamanho N*2048+4 (4 bytes finais de program_end_code),
                    // mas FUN_00104020 so le setores inteiros (N*2048). Ajustar o range para N setores
                    // faz sceCdStRead sinalizar EOF exatamente no ultimo setor lido pelo jogo.
                    uint32_t rangeSize = it->second.size;
                    if (rangeSize > 2048u && (rangeSize & 2047u) <= 4u && norm.find(".PSS") != std::string::npos)
                    {
                        rangeSize &= ~2047u;
                    }
                    ps2_stubs::registerCdIsoRange(norm, it->second.lsn, rangeSize);
                    std::fprintf(stderr, "[edo:cd] search \"%s\" -> lsn=0x%X size=0x%X\n",
                                 raw.c_str(), it->second.lsn, it->second.size);
                    setReturnS32(ctx, 1);
                    ctx->pc = getRegU32(ctx, 31);
                    return;
                }
            }
        }
        ctx->pc = getRegU32(ctx, 31);
        ps2_stubs::sceCdSearchFile(rdram, ctx, runtime);
    }

    // 0x00162808: sceSifBindRpc(client, sid, mode) com espera ativa pelas threads do IOP.
    void sifBindRpcBlocking(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        const uint32_t sid = getRegU32(ctx, 5);
        const uint32_t mode = getRegU32(ctx, 6);

        if (runtime && (mode & 1u) == 0u)
        {
            constexpr uint64_t kSliceCycles = 294912000ull / 1000ull; // 1 ms de EE
            constexpr int kMaxSlices = 2000;
            int slices = 0;
            while (!PS2IopTransport::canBindRpc(runtime, sid) && slices < kMaxSlices)
            {
                runtime->eeScheduler().accountCycles(static_cast<uint32_t>(kSliceCycles));
                ++slices;
            }
            if (slices > 0)
            {
                std::fprintf(stderr, "[edo] sceSifBindRpc sid=0x%X: esperou %d ms pelo IOP%s\n",
                             sid, slices, slices >= kMaxSlices ? " (TIMEOUT)" : "");
            }
        }

        ctx->pc = getRegU32(ctx, 31);
        ps2_stubs::sceSifBindRpc(rdram, ctx, runtime);
    }

    // 0x0019FEC0: atualizacao hierarquica da matriz mundo de nos da cena (world = parent.world * local).
    // O codigo gerado pelo PS2Recomp tem bugs em vsqi/vlqi/vlqd (vsqi $vf0, ($vi1++) troca fs/it,
    // corrompe $vi0 e escreve em RDRAM 0x00000010 em vez de VU0 Data RAM), zerando todas as matrizes
    // a partir do 1o no filho. Reimplementamos fielmente em C++ mantendo exatamente a mesma semantica.
    void updateNodeWorldMatrix_0019fec0(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        (void)runtime;
        uint32_t node = getRegU32(ctx, 4);
        if (node == 0u)
        {
            ctx->pc = getRegU32(ctx, 31);
            return;
        }

        uint32_t chain[256];
        size_t count = 0;
        size_t topDirty = 0;
        uint32_t cur = node;
        while (cur != 0u && count < 255u)
        {
            const uint8_t *p = getConstMemPtr(rdram, cur);
            if (!p)
                break;
            if (static_cast<int8_t>(p[0x8D]) != 0)
                topDirty = count;
            chain[count++] = cur;
            uint32_t parent = 0;
            std::memcpy(&parent, p + 0x80, 4);
            cur = parent;
        }
        if (count == 0)
        {
            ctx->pc = getRegU32(ctx, 31);
            return;
        }

        auto mulMat4 = [](float out[16], const float a[16], const float b[16]) {
            for (int c = 0; c < 4; ++c)
            {
                const float bx = b[c * 4 + 0];
                const float by = b[c * 4 + 1];
                const float bz = b[c * 4 + 2];
                const float bw = b[c * 4 + 3];
                for (int r = 0; r < 4; ++r)
                {
                    out[c * 4 + r] = a[0 * 4 + r] * bx + a[1 * 4 + r] * by +
                                     a[2 * 4 + r] * bz + a[3 * 4 + r] * bw;
                }
            }
        };

        float world[16]{};
        size_t idx = topDirty;
        if (idx + 1u < count)
        {
            const uint8_t *parentPtr = getConstMemPtr(rdram, chain[idx + 1u]);
            if (parentPtr)
                std::memcpy(world, parentPtr, 64);
            for (size_t step = idx + 1u; step-- > 0;)
            {
                uint8_t *nodePtr = getMemPtr(rdram, chain[step]);
                if (!nodePtr)
                    break;
                float local[16];
                float nextWorld[16];
                std::memcpy(local, nodePtr + 0x40, 64);
                mulMat4(nextWorld, world, local);
                std::memcpy(world, nextWorld, 64);
                std::memcpy(nodePtr, world, 64);
                nodePtr[0x8D] = 0;
            }
        }
        else
        {
            uint8_t *rootPtr = getMemPtr(rdram, chain[idx]);
            if (rootPtr)
            {
                std::memcpy(world, rootPtr + 0x40, 64);
                std::memcpy(rootPtr, world, 64);
                rootPtr[0x8D] = 0;
            }
            for (size_t step = idx; step-- > 0;)
            {
                uint8_t *nodePtr = getMemPtr(rdram, chain[step]);
                if (!nodePtr)
                    break;
                float local[16];
                float nextWorld[16];
                std::memcpy(local, nodePtr + 0x40, 64);
                mulMat4(nextWorld, world, local);
                std::memcpy(world, nextWorld, 64);
                std::memcpy(nodePtr, world, 64);
                nodePtr[0x8D] = 0;
            }
        }

        ctx->pc = getRegU32(ctx, 31);
    }

    // 0x003D5700: helper na fronteira do CreateGapFunctions (chamado por BTL.BIN e ADV.BIN).
    // Se int16(a0) < int16(a1), retorna float(int32(a0)) / float(int32(a1)); senao retorna 1.0f.
    void ratioClamp1f_003d5700(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        (void)rdram;
        (void)runtime;
        const int32_t raw0 = static_cast<int32_t>(getRegU32(ctx, 4));
        const int32_t raw1 = static_cast<int32_t>(getRegU32(ctx, 5));
        const int16_t s0 = static_cast<int16_t>(raw0 & 0xFFFF);
        const int16_t s1 = static_cast<int16_t>(raw1 & 0xFFFF);
        ctx->f[0] = (s0 < s1) ? (static_cast<float>(raw0) / static_cast<float>(raw1)) : 1.0f;
        ctx->pc = getRegU32(ctx, 31);
    }

    // 0x00726550 (overlay BTL): ponto de entrada de FUN_00726568 chamado por
    // FUN_003827f0 (0x00382804) no ELF principal. O Ghidra exportou apenas o
    // corpo do loop (0x00726560 / 0x00726568), omitindo o prólogo em 0x00726550.
    void ovlBtlFunc00726550(uint8_t *rdram, R5900Context *ctx, PS2Runtime * /*runtime*/)
    {
        const uint32_t a0 = getRegU32(ctx, 4);
        int32_t count = 0;
        uint32_t lastA1 = getRegU32(ctx, 5);
        for (int32_t a2 = 0; a2 < 3; ++a2)
        {
            const uint32_t ptrAddr = a0 + static_cast<uint32_t>(a2) * 4u;
            const uint8_t *pEntry = getConstMemPtr(rdram, ptrAddr);
            if (!pEntry)
                break;
            uint32_t a1 = 0;
            std::memcpy(&a1, pEntry, 4);
            lastA1 = a1;
            const uint8_t *obj = getConstMemPtr(rdram, a1);
            if (!obj)
                continue;
            const uint8_t b0 = obj[0];
            if (b0 == 0u)
                continue;
            uint32_t w4 = 0;
            std::memcpy(&w4, obj + 4, 4);
            if (w4 != 0u)
                ++count;
        }
        SET_GPR_S32(ctx, 2, count);
        SET_GPR_S32(ctx, 3, 0);
        SET_GPR_S32(ctx, 5, static_cast<int32_t>(lastA1));
        SET_GPR_S32(ctx, 6, 3);
        ctx->pc = getRegU32(ctx, 31);
    }

    // 0x00100270: ativacao de overlay MWo3 chamada por FUN_001c3150(slot, filename).
    // Troca os entrypoints do overlay ativo na g_sparseFunctionTable ANTES de
    // FUN_00100270 zerar o .bss e executar os construtores estaticos (.ctors) via FUN_0011a0b0.
    void activateOverlay(PS2Runtime *runtime, uint32_t overlayId, const char *name, uint32_t base, uint32_t size)
    {
        static std::mutex mu;
        static uint32_t activeId = 0;
        static const EdoOverlayEntry *activeEntries = nullptr;
        static size_t activeCount = 0;

        std::lock_guard<std::mutex> lock(mu);
        if (activeId == overlayId && activeEntries != nullptr)
        {
            return;
        }

        const EdoOverlayEntry *nextEntries = nullptr;
        size_t nextCount = 0;
        switch (overlayId)
        {
#ifdef EDO_HAS_OVL_BTL
        case 1u:
            nextEntries = ::edoOverlayEntries_btl(&nextCount);
            break;
#endif
#ifdef EDO_HAS_OVL_ADV
        case 2u:
            nextEntries = ::edoOverlayEntries_adv(&nextCount);
            break;
#endif
#ifdef EDO_HAS_OVL_ETC
        case 3u:
            nextEntries = ::edoOverlayEntries_etc(&nextCount);
            break;
#endif
        default:
            break;
        }

        if (activeEntries != nullptr)
        {
            if (activeId == 1u)
            {
                g_edoDiagBattleActive.store(false, std::memory_order_relaxed);
                edo_debug::BattleDebugger::instance().onBtlOverlayDeactivated(*runtime);
                runtime->replaceFunction(0x00726550u, nullptr);
            }
            for (size_t i = 0; i < activeCount; ++i)
            {
                runtime->replaceFunction(activeEntries[i].address, nullptr);
            }
            activeEntries = nullptr;
            activeCount = 0;
            activeId = 0;
            g_activeOverlayId.store(0u, std::memory_order_relaxed);
        }

        if (nextEntries != nullptr && nextCount > 0)
        {
            for (size_t i = 0; i < nextCount; ++i)
            {
                runtime->registerFunction(nextEntries[i].address, nextEntries[i].fn);
            }
            if (overlayId == 1u)
            {
                runtime->registerFunction(0x00726550u, &ovlBtlFunc00726550);
                edo_debug::BattleDebugger::instance().onBtlOverlayActivated(*runtime);
                g_edoDiagBattleActive.store(true, std::memory_order_relaxed);
            }
            activeEntries = nextEntries;
            activeCount = nextCount;
            activeId = overlayId;
            g_activeOverlayId.store(overlayId, std::memory_order_relaxed);
            std::fprintf(stderr, "[edo:ovl] ativo id=%u (%s) base=0x%08X size=0x%X (%zu entrypoints)\n",
                         overlayId, name ? name : "?", base, size, nextCount);
            std::fflush(stderr);
        }
        else
        {
            std::fprintf(stderr, "[edo:ovl] AVISO: overlay id=%u (%s) nao recompilado (base=0x%08X size=0x%X)\n",
                         overlayId, name ? name : "?", base, size);
            std::fflush(stderr);
        }
    }

    void overlayActivateHook(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        if (ctx->pc == 0x00100270u && runtime != nullptr)
        {
            const uint32_t base = getRegU32(ctx, 4);
            const uint32_t size = getRegU32(ctx, 5);
            const uint8_t *hdr = getConstMemPtr(rdram, base);
            if (hdr != nullptr)
            {
                uint32_t magic = 0;
                uint32_t overlayId = 0;
                std::memcpy(&magic, hdr + 0, 4);
                std::memcpy(&overlayId, hdr + 4, 4);
                if (magic == 0x336F574Du) // "MWo3"
                {
                    char nameBuf[33]{};
                    std::memcpy(nameBuf, hdr + 0x20, 32);
                    activateOverlay(runtime, overlayId, nameBuf, base, size);
                    updatePresentationMode(rdram);
                }
            }
        }
        FUN_00100270_0x100270(rdram, ctx, runtime);
    }

    // 0x001629E8: sceSifCallRpc com trace opcional (EDO_TRACE_RPC=1).
    void sifCallRpcTraced(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        static const bool enabled = [] {
            const char *v = std::getenv("EDO_TRACE_RPC");
            return v && *v && *v != '0';
        }();
        static uint64_t entries = 0;
        ++entries;

        const uint32_t client = getRegU32(ctx, 4);
        const uint32_t fno = getRegU32(ctx, 5);
        const uint32_t mode = getRegU32(ctx, 6);
        const uint32_t ra = getRegU32(ctx, 31);
        const auto t0 = std::chrono::steady_clock::now();

        if (enabled && (entries <= 60 || entries % 2000 == 0))
        {
            std::fprintf(stderr, "[edo:rpc] -> #%llu client=0x%X fno=0x%X mode=%u ra=0x%X\n",
                         static_cast<unsigned long long>(entries), client, fno, mode, ra);
        }

        ctx->pc = ra;
        ps2_syscalls::sceSifCallRpc(rdram, ctx, runtime);

        if (enabled && (entries <= 60 || entries % 2000 == 0))
        {
            const auto us = std::chrono::duration_cast<std::chrono::microseconds>(
                                std::chrono::steady_clock::now() - t0)
                                .count();
            std::fprintf(stderr, "[edo:rpc] <- #%llu client=0x%X fno=0x%X ret=%d %lldus\n",
                         static_cast<unsigned long long>(entries), client, fno,
                         static_cast<int32_t>(getRegU32(ctx, 2)), static_cast<long long>(us));
        }
    }

    struct SdkBinding
    {
        uint32_t address;
        const char *handler;
    };

    constexpr SdkBinding kSdkBindings[] = {
#include "edo_sdk_bindings.inc"
    };

    void configureDiscImage()
    {
        const char *iso = std::getenv("EDO_ISO");
        if (!iso || !*iso)
        {
            return;
        }
        PS2Runtime::IoPaths paths = PS2Runtime::getIoPaths();
        paths.cdImage = iso;
        PS2Runtime::setIoPaths(paths);
        std::fprintf(stderr, "[edo] cdImage = %s\n", iso);
    }

    std::optional<PS2Runtime::RecompiledFunction> resolveHandler(std::string_view name)
    {
        const std::string_view syscall = ps2_runtime_calls::resolveSyscallName(name);
        if (!syscall.empty())
        {
#define EDO_RESOLVE_SYSCALL(n) \
    if (syscall == std::string_view{#n}) return &ps2_syscalls::n;
            PS2_SYSCALL_LIST(EDO_RESOLVE_SYSCALL)
#undef EDO_RESOLVE_SYSCALL
        }
        const std::string_view stub = ps2_runtime_calls::resolveStubName(name);
        if (!stub.empty())
        {
#define EDO_RESOLVE_STUB(n) \
    if (stub == std::string_view{#n}) return &ps2_stubs::n;
            PS2_STUB_LIST(EDO_RESOLVE_STUB)
#undef EDO_RESOLVE_STUB
        }
        return std::nullopt;
    }

    std::unordered_map<uint32_t, PS2Runtime::RecompiledFunction> &sdkHandlers()
    {
        static std::unordered_map<uint32_t, PS2Runtime::RecompiledFunction> handlers;
        return handlers;
    }

    void sdkTrampoline(uint8_t *rdram, R5900Context *ctx, PS2Runtime *runtime)
    {
        const uint32_t entry = ctx->pc;
        const auto it = sdkHandlers().find(entry);
        ctx->pc = getRegU32(ctx, 31);
        if (it == sdkHandlers().end())
        {
            std::fprintf(stderr, "[edo] trampolim sem handler para 0x%08X\n", entry);
            setReturnS32(ctx, -1);
            return;
        }
        it->second(rdram, ctx, runtime);
    }

    void apply(PS2Runtime &runtime)
    {
#ifdef EDO_HAS_CTORS
        ::edoRegisterCtorFunctions(runtime);
#endif
#ifdef EDO_HAS_PARALLEL_GS
        edo_parallel_gs::installIfRequested(runtime);
#endif
        configureDiscImage();

        size_t bound = 0;
        for (const SdkBinding &b : kSdkBindings)
        {
            const auto handler = resolveHandler(b.handler);
            if (!handler)
            {
                std::fprintf(stderr, "[edo] handler '%s' não existe no runtime (0x%08X)\n", b.handler, b.address);
                continue;
            }
            sdkHandlers()[b.address] = *handler;
            if (runtime.replaceFunction(b.address, sdkTrampoline))
            {
                ++bound;
            }
        }
        std::fprintf(stderr, "[edo] %zu/%zu SDK bindings aplicados\n", bound, std::size(kSdkBindings));

        // Bindings de libmpeg e sifheap que o ps2_analyzer nao identificou automaticamente.
        sdkHandlers()[0x001595E0u] = &ps2_stubs::sceMpegDelete;
        runtime.replaceFunction(0x001595E0u, sdkTrampoline);
        sdkHandlers()[0x00159748u] = &ps2_stubs::sceMpegIsEnd;
        runtime.replaceFunction(0x00159748u, sdkTrampoline);
        sdkHandlers()[0x00159758u] = &ps2_stubs::sceMpegIsRefBuffEmpty;
        runtime.replaceFunction(0x00159758u, sdkTrampoline);
        sdkHandlers()[0x00166F40u] = &ps2_stubs::sceSifFreeIopHeap;
        runtime.replaceFunction(0x00166F40u, sdkTrampoline);

        // 0x0015D820: sceMpegDemuxPssRing com backpressure de audio (aoBuf) e fatia maxima de 16 KiB.
        // Evita que FUN_001046a0 (pcmCallback) estoure o buffer EE de 48 KiB e retorne 0, o que
        // descartaria pacotes de tamanho impar (4073 bytes) e desalinharia os samples PCM 16-bit.
        runtime.replaceFunction(0x0015D820u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
            const uint32_t ao = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617B18u));
            if (ao != 0u)
            {
                const uint8_t *aoPtr = getConstMemPtr(r, ao);
                if (aoPtr)
                {
                    int32_t aoState = 0, aoCount = 0, aoSize = 0;
                    std::memcpy(&aoState, aoPtr + 0x00u, 4);
                    std::memcpy(&aoCount, aoPtr + 0x38u, 4);
                    std::memcpy(&aoSize, aoPtr + 0x3Cu, 4);
                    const int32_t freeSpace = (aoState == 0) ? aoSize : (aoSize - aoCount);
                    if (aoSize > 0 && freeSpace < 16384)
                    {
                        if (rt)
                        {
                            rt->eeScheduler().accountCycles(100000u);
                        }
                        setReturnS32(c, 0);
                        c->pc = getRegU32(c, 31);
                        return;
                    }
                }
            }
            const uint32_t avail = getRegU32(c, 6);
            if (avail > 16384u)
            {
                SET_GPR_U32(c, 6, 16384u);
            }
            c->pc = getRegU32(c, 31);
            ps2_stubs::sceMpegDemuxPssRing(r, c, rt);
        });

        // Sobrescreve handlers genéricos com versões específicas/instrumentadas.
        runtime.replaceFunction(0x00100270u, overlayActivateHook);
        runtime.replaceFunction(0x0010DD00u, renderCamBuildProjection_0010dd00);
        runtime.replaceFunction(0x0010E530u, renderCamUnproject_0010e530);
        runtime.replaceFunction(0x0010F1B0u, projectSpriteVertex_0010f1b0);
        runtime.replaceFunction(0x001D14D0u, emitSprite2D_001d14d0);
        runtime.replaceFunction(0x00108600u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
            updatePresentationMode(r);
            commitHdFrameState(r);
            FUN_00108600_0x108600(r, c, rt);
        });
        runtime.replaceFunction(0x001E6500u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
            const uint32_t obj = getRegU32(c, 4);
            FUN_001e6500_0x1e6500(r, c, rt);
            if (obj != 0u)
            {
                if (const uint8_t *p = getConstMemPtr(r, obj))
                {
                    int16_t st = -1;
                    std::memcpy(&st, p, sizeof(st));
                    g_hdFrame.splashStep = static_cast<int>(st);
                }
            }
        });
#ifdef EDO_HAS_PARALLEL_GS
        {
            const auto &hdReg = edo_hd::AssetRegistry::instance();
            edo_parallel_gs::setTextureHashTracking(
                hdReg.hasAnyAssets() || hdReg.isLogHashesEnabled() || hdReg.isDumpEnabled());
        }
#endif
        ps2_runtime_set_presentation_mode(isWidescreenEnabled() ? kPresFull16x9 : kPresPillarboxBlack4x3);
        runtime.replaceFunction(0x001007D0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
            // FUN_001007d0 e o yield (RotateThreadReadyQueue(0x7d)) usado em busy-loops
            // pelas threads do player de FMV (.PSS). Contabilizar ~0.5 ms de ciclos EE
            // por yield evita centenas de milhares de excecoes C++ por VSync (~5 FPS -> 60 FPS).
            if (rt)
            {
                rt->eeScheduler().accountCycles(150000u);
            }
            FUN_001007d0_0x1007d0(r, c, rt);
        });
        runtime.replaceFunction(0x0019FEC0u, updateNodeWorldMatrix_0019fec0);
        edo_debug::BattleDebugger::instance().initFromEnv();
        edo_debug::BattleDebugger::instance().installCoreHooks(runtime);
        // EDO_ALLOW_PTRACE=1 libera attach de eu-stack/gdb sem sudo mesmo com
        // yama ptrace_scope=1 (amostragem de pilha da GameThread).
        if (const char *pt = std::getenv("EDO_ALLOW_PTRACE"); pt && *pt && *pt != '0')
        {
            prctl(PR_SET_PTRACER, PR_SET_PTRACER_ANY, 0, 0, 0);
        }
        runtime.replaceFunction(0x003D5700u, ratioClamp1f_003d5700);
        runtime.replaceFunction(0x0015F068u, ttyWrite);
        runtime.replaceFunction(0x00162808u, sifBindRpcBlocking);
        runtime.replaceFunction(0x001629E8u, sifCallRpcTraced);
        runtime.replaceFunction(0x001733C0u, cdLayerSearchFile);
        runtime.replaceFunction(0x0017A610u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
            // FUN_00118ca0 tenta alocar 0x016CD6F0 bytes (contando com EndOfHeap() == 0x01FF8000
            // no PS2 real, o que deixaria ~8 KiB livres no sbrk). Como o PS2Recomp limita o heap
            // em 0x01F00000 para reservar pilhas de callbacks assincronos, o fallback guloso
            // (`while (!p) size -= 0x100`) consome 100% do sbrk e deixa < 256 bytes para a newlib.
            // Ao entrar na luta livre (BTL), strtod/Balloc recebe NULL de _malloc_r e entra em
            // loop infinito em FUN_0017bcc0 (lshift). Preservamos 64 KiB no sbrk para a newlib.
            const uint32_t ra = getRegU32(c, 31);
            if (ra == 0x00118D3Cu || ra == 0x00118D58u)
            {
                const uint32_t reqSize = getRegU32(c, 4);
                const uint32_t heapLimit = rt ? rt->guestHeapLimit() : 0x01F00000u;
                uint32_t sbrkPtr = 0u;
                if (const uint8_t *p = getConstMemPtr(r, 0x0040F774u))
                {
                    std::memcpy(&sbrkPtr, p, sizeof(sbrkPtr));
                }
                constexpr uint64_t kNewlibHeapReserve = 0x10000u; // 64 KiB para newlib/Balloc
                if (sbrkPtr != 0u &&
                    static_cast<uint64_t>(sbrkPtr) + static_cast<uint64_t>(reqSize) + kNewlibHeapReserve >
                        static_cast<uint64_t>(heapLimit))
                {
                    setReturnU32(c, 0u);
                    c->pc = ra;
                    return;
                }
            }
            FUN_0017a610_0x17a610(r, c, rt);
        });

        if (const char *tm = std::getenv("EDO_TRACE_MENU"); tm && *tm && *tm != '0')
        {
            runtime.replaceFunction(0x00396B90u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int frames = 0;
                static auto lastFrame = std::chrono::steady_clock::now();
                const auto t0 = std::chrono::steady_clock::now();
                const uint32_t obj = getRegU32(c, 4);
                FUN_00396b90_0x396b90(r, c, rt);
                const auto t1 = std::chrono::steady_clock::now();
                ++frames;
                const auto dtMs = std::chrono::duration_cast<std::chrono::microseconds>(t0 - lastFrame).count() / 1000.0;
                const auto updUs = std::chrono::duration_cast<std::chrono::microseconds>(t1 - t0).count();
                lastFrame = t0;
                if (frames <= 120 || (frames % 10) == 0)
                {
                    int32_t st = -1, sel = -1;
                    float anim = 0.0f;
                    if (const uint8_t *p = getConstMemPtr(r, obj))
                    {
                        std::memcpy(&st, p + 0x00u, 4);
                        std::memcpy(&sel, p + 0x24u, 4);
                        std::memcpy(&anim, p + 0x28u, 4);
                    }
                    std::fprintf(stderr, "[edo:menu] f=%d dt=%.2fms upd=%lldus st=%d sel=%d anim=%.3f\n",
                                 frames, dtMs, static_cast<long long>(updUs), st, sel, anim);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x003972E0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int frames = 0;
                const auto t0 = std::chrono::steady_clock::now();
                FUN_003972e0_0x3972e0(r, c, rt);
                const auto drawUs = std::chrono::duration_cast<std::chrono::microseconds>(
                                        std::chrono::steady_clock::now() - t0)
                                        .count();
                if (++frames <= 120 || (frames % 10) == 0)
                {
                    std::fprintf(stderr, "[edo:menu] draw f=%d %lldus\n", frames, static_cast<long long>(drawUs));
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x00108600u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                updatePresentationMode(r);
                const uint32_t menuObj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617D10u));
                const auto t0 = std::chrono::steady_clock::now();
                FUN_00108600_0x108600(r, c, rt);
                if (menuObj)
                {
                    static int f = 0;
                    const auto us = std::chrono::duration_cast<std::chrono::microseconds>(
                                        std::chrono::steady_clock::now() - t0)
                                        .count();
                    if (++f <= 120 || (f % 10) == 0)
                    {
                        std::fprintf(stderr, "[edo:menu] swap/108600 f=%d %lldus\n", f, static_cast<long long>(us));
                        std::fflush(stderr);
                    }
                }
            });
        }

        if (const char *tf = std::getenv("EDO_TRACE_FMV"); tf && *tf && *tf != '0')
        {
            runtime.replaceFunction(0x001E1390u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                const uint32_t movieId = getRegU32(c, 4);
                const uint32_t flags = getRegU32(c, 5);
                std::fprintf(stderr, "[edo:fmv] -> reproduzindo .PSS id=%u flags=0x%X\n", movieId, flags);
                std::fflush(stderr);
                FUN_001e1390_0x1e1390(r, c, rt);
                std::fprintf(stderr, "[edo:fmv] <- .PSS id=%u finalizado (ret=%d)\n",
                             movieId, static_cast<int32_t>(getRegU32(c, 2)));
                std::fflush(stderr);
            });
            runtime.replaceFunction(0x001057B0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                FUN_001057b0_0x1057b0(r, c, rt);
                if (getRegU32(c, 2) != 0u || (++n % 30 == 0))
                {
                    const uint32_t ctrl = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617B3Cu));
                    const uint32_t vo = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617B28u));
                    const uint32_t ao = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617B18u));
                    const uint32_t mp = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617B14u));
                    const uint8_t ctrlState = ctrl ? *getConstMemPtr(r, ctrl + 0x3Au) : 0xFF;
                    const int32_t voCnt = vo ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, vo + 0x1Cu)) : -1;
                    const int32_t voMax = vo ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, vo + 0x20u)) : -1;
                    const int32_t aoState = ao ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, ao)) : -1;
                    const int32_t aoSent = ao ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, ao + 0x54u)) : -1;
                    const int32_t mpFrames = mp ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, mp + 0x08u)) : -1;
                    std::fprintf(stderr, "[edo:fmv] poll #%d done=%u ctrlSt=%u vo=%d/%d ao=(st=%d sent=%d) mpFrames=%d\n",
                                 n, getRegU32(c, 2), ctrlState, voCnt, voMax, aoState, aoSent, mpFrames);
                    std::fflush(stderr);
                }
            });
        }

        if (const char *tb = std::getenv("EDO_TRACE_BOOT"); tb && *tb && *tb != '0')
        {
            static auto wrapBoot = [](const char *name, PS2Runtime::RecompiledFunction orig) {
                return [name, orig](uint8_t *rdram, R5900Context *ctx, PS2Runtime *rt) {
                    std::fprintf(stderr, "[edo:boot] -> %s (a0=0x%X a1=0x%X ra=0x%X)\n",
                                 name, getRegU32(ctx, 4), getRegU32(ctx, 5), getRegU32(ctx, 31));
                    std::fflush(stderr);
                    orig(rdram, ctx, rt);
                    std::fprintf(stderr, "[edo:boot] <- %s (v0=0x%X)\n", name, getRegU32(ctx, 2));
                    std::fflush(stderr);
                };
            };
            (void)wrapBoot;
            runtime.replaceFunction(0x001C1B70u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001c1b70 (IOP init)\n"); std::fflush(stderr);
                FUN_001c1b70_0x1c1b70(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001c1b70\n"); std::fflush(stderr);
            });
            runtime.replaceFunction(0x00106100u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_00106100 (pc=0x%X ra=0x%X)\n", c->pc, getRegU32(c, 31)); std::fflush(stderr);
                FUN_00106100_0x106100(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_00106100 (pc=0x%X ra=0x%X)\n", c->pc, getRegU32(c, 31)); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001DFA00u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001dfa00 (sndbase.irx)\n"); std::fflush(stderr);
                FUN_001dfa00_0x1dfa00(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001dfa00\n"); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001DFA40u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001dfa40 (sound init)\n"); std::fflush(stderr);
                FUN_001dfa40_0x1dfa40(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001dfa40\n"); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001C5EA0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001c5ea0\n"); std::fflush(stderr);
                FUN_001c5ea0_0x1c5ea0(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001c5ea0\n"); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001C1C40u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001c1c40 (cri_adxi.irx)\n"); std::fflush(stderr);
                FUN_001c1c40_0x1c1c40(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001c1c40\n"); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001E6B20u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001e6b20 (main game thread)\n"); std::fflush(stderr);
                FUN_001e6b20_0x1e6b20(r, c, rt);
            });
            runtime.replaceFunction(0x001C2310u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001c2310 (CVM table)\n"); std::fflush(stderr);
                FUN_001c2310_0x1c2310(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001c2310 pc=0x%X\n", c->pc); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001E7B10u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001e7b10\n"); std::fflush(stderr);
                FUN_001e7b10_0x1e7b10(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001e7b10 pc=0x%X\n", c->pc); std::fflush(stderr);
            });
            runtime.replaceFunction(0x001ECF50u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001ecf50 (boot screen/lang)\n"); std::fflush(stderr);
                FUN_001ecf50_0x1ecf50(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001ecf50 pc=0x%X\n", c->pc); std::fflush(stderr);
            });
            runtime.replaceFunction(0x00108E50u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                ++n;
                if (n <= 3 || n == 60 || n == 120) {
                    const uint32_t d_ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    const uint32_t d_98 = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE898u));
                    const uint32_t d_f0 = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8F0u));
                    const uint32_t d_f4 = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8F4u));
                    const uint32_t d_f8 = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8F8u));
                    const uint32_t d_fc = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8FCu));
                    auto st = [&](int tid) {
                        const auto *t = rt->eeScheduler().thread(tid);
                        return t ? static_cast<int>(t->status) : -1;
                    };
                    const auto *t1 = rt->eeScheduler().thread(1);
                    std::fprintf(stderr, "[edo:vsync] #%d ac=%u 98=%u f0=%u(st=%d) f4=%u(st=%d) f8=%u(st=%d pc=0x%X wait=%d wcnt=%u) fc=%u(st=%d)\n",
                                 n, d_ac, d_98, d_f0, st(d_f0), d_f4, st(d_f4), d_f8, st(d_f8),
                                 t1 ? t1->activeContext().pc : 0u,
                                 t1 ? static_cast<int>(t1->wait.reason) : -1,
                                 t1 ? t1->wakeupCount : 0u,
                                 d_fc, st(d_fc));
                    std::fflush(stderr);
                }
                FUN_00108e50_0x108e50(r, c, rt);
            });
            runtime.replaceFunction(0x001C3150u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                const uint32_t a0 = getRegU32(c, 4);
                const uint32_t a1 = getRegU32(c, 5);
                const uint8_t *s = a1 ? getConstMemPtr(r, a1) : nullptr;
                std::fprintf(stderr, "[edo:ovl] FUN_001c3150 a0=%u path=\"%s\" ra=0x%X\n",
                             a0, s ? reinterpret_cast<const char *>(s) : "(null)", getRegU32(c, 31));
                std::fflush(stderr);
                FUN_001c3150_0x1c3150(r, c, rt);
            });
            runtime.replaceFunction(0x00113680u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                FUN_00113680_0x113680(r, c, rt);
                static const int autoPressMode = [] {
                    const char *v = std::getenv("EDO_AUTO_PRESS");
                    if (!v || !*v || *v == '0')
                        return 0;
                    if (std::strcmp(v, "boot") == 0)
                        return 2;
                    if (std::strcmp(v, "menu") == 0)
                        return 3;
                    return 1;
                }();
                static int n = 0;
                ++n;
                if (autoPressMode == 3)
                {
                    const uint32_t sysPtr = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF0u - 0x3F4u));
                    uint32_t *padEdge = sysPtr ? reinterpret_cast<uint32_t *>(getMemPtr(r, sysPtr + 0x84u)) : nullptr;
                    if (!padEdge)
                        return;
                    const uint32_t gameStatePtr = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF0u - 0x230u));
                    const int32_t gameState = gameStatePtr ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, gameStatePtr)) : 0;
                    if (gameState == 3)
                    {
                        // Tela de titulo (FUN_001e4480): se estiver em s0==4 e selecao==1 (Load Game),
                        // aperta Up (0x1000) para ir para New Game (0) antes de confirmar.
                        const uint32_t titleObj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617CC4u));
                        if (titleObj)
                        {
                            const int32_t s0 = *reinterpret_cast<const int32_t *>(getConstMemPtr(r, titleObj));
                            const int32_t sel = *reinterpret_cast<const int32_t *>(getConstMemPtr(r, titleObj + 0x0Cu));
                            if (s0 == 1 && (n % 20) == 0)
                            {
                                *padEdge |= 0x840u;
                            }
                            else if (s0 == 4 && (n % 20) == 0)
                            {
                                *padEdge |= (sel != 0) ? 0x1000u : 0x0040u;
                            }
                        }
                    }
                    else if (gameState == 4)
                    {
                        // No menu principal (iRam00617d10 != 0), navega entre opcoes periodicamente se pedido.
                        const uint32_t menuObj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617D10u));
                        if (menuObj)
                        {
                            static int menuFrames = 0;
                            ++menuFrames;
                            if (menuFrames == 30 || menuFrames == 60 || menuFrames == 90)
                            {
                                // Right (0x2000) ou Down (0x4000) para trocar de opcao no carrossel
                                *padEdge |= 0x2000u;
                                std::fprintf(stderr, "[edo:menu] auto-press Right em menuFrames=%d\n", menuFrames);
                                std::fflush(stderr);
                            }
                        }
                    }
                    else if (n >= 90 && (n % 30) == 0)
                    {
                        *padEdge |= 0x840u;
                    }
                    return;
                }
                const bool allowPress = (autoPressMode == 1) || (autoPressMode == 2 && n <= 420);
                if (allowPress && n >= 90 && (n % 60) == 0) {
                    const uint32_t sysPtr = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF0u - 0x3F4u));
                    if (sysPtr) {
                        uint32_t *padEdge = reinterpret_cast<uint32_t *>(getMemPtr(r, sysPtr + 0x84u));
                        if (padEdge) {
                            *padEdge |= 0x840u; // Cross (0x40) | Start (0x800)
                        }
                    }
                }
            });
            runtime.replaceFunction(0x001D5760u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 5 || n % 120 == 0) {
                    std::fprintf(stderr, "[edo:sched] FUN_001d5760 #%d tid=%d\n", n, rt->eeScheduler().currentThreadId()); std::fflush(stderr);
                }
                FUN_001d5760_0x1d5760(r, c, rt);
            });
            runtime.replaceFunction(0x00108510u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 5) {
                    const uint8_t *p = getConstMemPtr(r, getRegU32(c, 4));
                    std::fprintf(stderr, "[edo:waitv] -> FUN_00108510 #%d p0=%u p1=%u p2=%u p2ad=%u\n",
                                 n, p ? p[0] : 0, p ? p[1] : 0, p ? p[2] : 0, p ? p[0x2ad] : 0);
                    std::fflush(stderr);
                }
                FUN_00108510_0x108510(r, c, rt);
                if (n <= 5) {
                    std::fprintf(stderr, "[edo:waitv] <- FUN_00108510 #%d pc=0x%X\n", n, c->pc);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x001D5200u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 10) {
                    std::fprintf(stderr, "[edo:sleep] FUN_001d5200 #%d task=0x%X frames=%d ra=0x%X\n",
                                 n, getRegU32(c, 4), static_cast<int32_t>(getRegU32(c, 5)), getRegU32(c, 31));
                    std::fflush(stderr);
                }
                FUN_001d5200_0x1d5200(r, c, rt);
            });
            runtime.replaceFunction(0x00108600u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                updatePresentationMode(r);
                commitHdFrameState(r);
                static int n = 0;
                if (++n <= 5) {
                    const uint32_t ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    std::fprintf(stderr, "[edo:frame] -> FUN_00108600 #%d ac=%u\n", n, ac); std::fflush(stderr);
                }
                FUN_00108600_0x108600(r, c, rt);
                if (n <= 5) {
                    const uint32_t ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    std::fprintf(stderr, "[edo:frame] <- FUN_00108600 #%d pc=0x%X ac=%u\n", n, c->pc, ac); std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x001E9250u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001e9250\n"); std::fflush(stderr);
                FUN_001e9250_0x1e9250(r, c, rt);
                std::fprintf(stderr, "[edo:boot] <- FUN_001e9250 pc=0x%X\n", c->pc); std::fflush(stderr);
            });
            runtime.replaceFunction(0x0012FBE0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 10) {
                    std::fprintf(stderr, "[edo:cri] -> FUN_0012fbe0 (sleep main) #%d tid=%d\n", n, rt->eeScheduler().currentThreadId());
                    std::fflush(stderr);
                }
                FUN_0012fbe0_0x12fbe0(r, c, rt);
                if (n <= 10) {
                    const uint32_t ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    std::fprintf(stderr, "[edo:cri] <- FUN_0012fbe0 #%d ac=%u pc=0x%X\n", n, ac, c->pc);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x0012FB60u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                const int id = ++n;
                if (id <= 6) {
                    const uint32_t ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    const auto *t1 = rt->eeScheduler().thread(1);
                    const auto *t3 = rt->eeScheduler().thread(3);
                    std::fprintf(stderr, "[edo:cri] -> FUN_0012fb60 #%d tid=%d ac=%u p1=%d p3=%d\n",
                                 id, rt->eeScheduler().currentThreadId(), ac,
                                 t1 ? t1->currentPriority : -1, t3 ? t3->currentPriority : -1);
                    std::fflush(stderr);
                }
                FUN_0012fb60_0x12fb60(r, c, rt);
                if (id <= 6) {
                    const uint32_t ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    std::fprintf(stderr, "[edo:cri] <- FUN_0012fb60 #%d ac=%u pc=0x%X\n", id, ac, c->pc);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x0012EC98u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 10 && rt->eeScheduler().currentThreadId() == 1) {
                    const uint32_t ac = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x3EE8ACu));
                    std::fprintf(stderr, "[edo:cri] -> FUN_0012ec98 (SleepThread) tid=1 ac=%u ra=0x%X\n", ac, getRegU32(c, 31));
                    std::fflush(stderr);
                }
                FUN_0012ec98_0x12ec98(r, c, rt);
            });
            runtime.replaceFunction(0x001E68E0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_001e68e0 (boot wait DONE!)\n"); std::fflush(stderr);
                FUN_001e68e0_0x1e68e0(r, c, rt);
            });
            runtime.replaceFunction(0x001E4310u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 5 || n % 60 == 0) {
                    std::fprintf(stderr, "[edo:state] FUN_001e4310 (state 2 intro/logo) #%d\n", n); std::fflush(stderr);
                }
                FUN_001e4310_0x1e4310(r, c, rt);
            });
            runtime.replaceFunction(0x001E4480u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                static int lastS0 = -999, lastS6 = -999;
                FUN_001e4480_0x1e4480(r, c, rt);
                const uint32_t obj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617CC4u));
                const int32_t s0 = obj ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, obj)) : -1;
                const int32_t s6 = obj ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, obj + 0x18u)) : -1;
                if (++n <= 5 || n % 60 == 0 || s0 != lastS0 || s6 != lastS6) {
                    lastS0 = s0; lastS6 = s6;
                    const uint32_t o7 = obj ? *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, obj + 0x1Cu)) : 0;
                    const uint32_t ob = obj ? *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, obj + 0x2Cu)) : 0;
                    const uint32_t oc = obj ? *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, obj + 0x30u)) : 0;
                    std::fprintf(stderr, "[edo:state] FUN_001e4480 #%d s0=%d s6=%d o7=0x%X ob=0x%X oc=0x%X\n",
                                 n, s0, s6, o7, ob, oc);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x001EF8E0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int lastS8 = -999, lastSc = -999;
                FUN_001ef8e0_0x1ef8e0(r, c, rt);
                const uint32_t obj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF0u - 0x1F0u));
                const int32_t s8 = obj ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, obj + 8u)) : -1;
                const int32_t sc = obj ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, obj + 12u)) : -1;
                if (s8 != lastS8 || sc != lastSc) {
                    lastS8 = s8; lastSc = sc;
                    std::fprintf(stderr, "[edo:state] FUN_001ef8e0 s8=%d sc=%d\n", s8, sc);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x001EFB70u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int lastSt = -999;
                FUN_001efb70_0x1efb70(r, c, rt);
                const uint32_t obj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF0u - 0x1E4u));
                const int32_t st = obj ? *reinterpret_cast<const int32_t *>(getConstMemPtr(r, obj)) : -1;
                if (st != lastSt) {
                    lastSt = st;
                    std::fprintf(stderr, "[edo:state] FUN_001efb70 st=%d\n", st);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x00184D20u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:fade] FUN_00184d20 frames=%u col=0x%08X ra=0x%X\n",
                             getRegU32(c, 5), getRegU32(c, 6), getRegU32(c, 31));
                std::fflush(stderr);
                FUN_00184d20_0x184d20(r, c, rt);
            });
            runtime.replaceFunction(0x00184E60u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:fade] FUN_00184e60 frames=%u c0=0x%08X c1=0x%08X ra=0x%X\n",
                             getRegU32(c, 5), getRegU32(c, 6), getRegU32(c, 7), getRegU32(c, 31));
                std::fflush(stderr);
                FUN_00184e60_0x184e60(r, c, rt);
            });
            runtime.replaceFunction(0x001D5540u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 3 || n % 60 == 0) {
                    const uint32_t gp = 0x617EF0u;
                    const uint32_t pSound = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, gp - 0x294u));
                    const uint32_t pFdec = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, gp - 0x214u));
                    std::fprintf(stderr, "[edo:wait] FUN_001d5540 #%d ra=0x%X iGp_fd6c=0x%X psGp_fdec=0x%X\n",
                                 n, getRegU32(c, 31), pSound, pFdec);
                    std::fflush(stderr);
                }
                FUN_001d5540_0x1d5540(r, c, rt);
            });
            runtime.replaceFunction(0x001DFCC0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int last = -999;
                FUN_001dfcc0_0x1dfcc0(r, c, rt);
                int v = static_cast<int32_t>(getRegU32(c, 2));
                if (v != last) { last = v; std::fprintf(stderr, "[edo:wait] FUN_001dfcc0(sound) -> %d\n", v); std::fflush(stderr); }
            });
            runtime.replaceFunction(0x001C2130u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int last = -999;
                FUN_001c2130_0x1c2130(r, c, rt);
                int v = static_cast<int32_t>(getRegU32(c, 2));
                if (v != last) { last = v; std::fprintf(stderr, "[edo:wait] FUN_001c2130(cvm) -> %d\n", v); std::fflush(stderr); }
            });
            runtime.replaceFunction(0x001E6500u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int last = -999;
                static int16_t lastState = -999;
                const uint32_t obj = getRegU32(c, 4);
                FUN_001e6500_0x1e6500(r, c, rt);
                int v = static_cast<int32_t>(getRegU32(c, 2));
                int16_t st = obj ? *reinterpret_cast<const int16_t *>(getConstMemPtr(r, obj)) : -1;
                g_hdFrame.splashStep = static_cast<int>(st);
                if (v != last || st != lastState) {
                    last = v; lastState = st;
                    const uint32_t gp4 = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF4u));
                    const uint32_t langObj = *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, 0x617EF0u - 0x210u));
                    const uint32_t spr1 = langObj ? *reinterpret_cast<const uint32_t *>(getConstMemPtr(r, langObj + 4u)) : 0u;
                    std::fprintf(stderr, "[edo:wait] FUN_001e6500(splash) state=%d ret=%d gp4=0x%X langObj=0x%X spr1=0x%X\n",
                                 st, v, gp4, langObj, spr1);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x001D1180u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 12) {
                    const uint32_t obj = getRegU32(c, 4);
                    const int32_t *p = reinterpret_cast<const int32_t *>(getConstMemPtr(r, obj));
                    std::fprintf(stderr, "[edo:spr] FUN_001d1180 #%d obj=0x%X p0=%d flags=0x%X cnt=%d buf=0x%X max=%d\n",
                                 n, obj, p ? p[0] : -1, p ? p[1] : 0, p ? p[8] : -1, p ? p[11] : 0, p ? p[9] : -1);
                    std::fflush(stderr);
                }
                FUN_001d1180_0x1d1180(r, c, rt);
            });
            runtime.replaceFunction(0x0010F1B0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                const bool log = (++n <= 3);
                const uint32_t a0 = getRegU32(c, 4);
                const uint32_t a1 = getRegU32(c, 5);
                const uint32_t a2 = getRegU32(c, 6);
                projectSpriteVertex_0010f1b0(r, c, rt);
                if (log) {
                    const float *in = reinterpret_cast<const float *>(getConstMemPtr(r, a2));
                    const float *m = reinterpret_cast<const float *>(getConstMemPtr(r, a0 + 0x1c0u));
                    const int32_t *out = reinterpret_cast<const int32_t *>(getConstMemPtr(r, a1));
                    std::fprintf(stderr, "[edo:proj] #%d a0=0x%X in=(%.2f,%.2f,%.2f,%.2f) out=(0x%X,0x%X,0x%X,0x%X)\n",
                                 n, a0, in[0], in[1], in[2], in[3], out[0], out[1], out[2], out[3]);
                    std::fprintf(stderr, "[edo:proj]   m0=(%.2f,%.2f,%.2f,%.2f) m1=(%.2f,%.2f,%.2f,%.2f) m3=(%.2f,%.2f,%.2f,%.2f)\n",
                                 m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[12], m[13], m[14], m[15]);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x00113730u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                std::fprintf(stderr, "[edo:boot] -> FUN_00113730 (pad thread)\n"); std::fflush(stderr);
                FUN_00113730_0x113730(r, c, rt);
            });
            runtime.replaceFunction(0x0013E830u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 20) {
                    const uint8_t *s = getConstMemPtr(r, getRegU32(c, 4));
                    std::fprintf(stderr, "[edo:criErr] #%d msg=\"%s\" ra=0x%X\n",
                                 n, s ? reinterpret_cast<const char *>(s) : "(null)", getRegU32(c, 31));
                    std::fflush(stderr);
                }
                FUN_0013e830_0x13e830(r, c, rt);
            });
            runtime.replaceFunction(0x0011F9B0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                if (++n <= 20) {
                    const uint8_t *s1 = getConstMemPtr(r, getRegU32(c, 4));
                    const uint8_t *s2 = getConstMemPtr(r, getRegU32(c, 6));
                    std::fprintf(stderr, "[edo:rofsErr] #%d file=\"%s\" line=%u msg=\"%s\" code=%d ra=0x%X\n",
                                 n, s1 ? reinterpret_cast<const char *>(s1) : "(null)",
                                 getRegU32(c, 5), s2 ? reinterpret_cast<const char *>(s2) : "(null)",
                                 static_cast<int32_t>(getRegU32(c, 8)), getRegU32(c, 31));
                    std::fflush(stderr);
                }
                FUN_0011f9b0_0x11f9b0(r, c, rt);
            });
            runtime.replaceFunction(0x001402E0u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                const bool log = (++n <= 5);
                if (log) {
                    const uint8_t *s0 = getConstMemPtr(r, getRegU32(c, 4));
                    const uint8_t *s1 = getConstMemPtr(r, getRegU32(c, 5));
                    std::fprintf(stderr, "[edo:1402e0] -> #%d a0=\"%s\" a1=\"%s\" a2=0x%X a3=0x%X\n",
                                 n, s0 ? reinterpret_cast<const char *>(s0) : "",
                                 s1 ? reinterpret_cast<const char *>(s1) : "",
                                 getRegU32(c, 6), getRegU32(c, 7));
                    std::fflush(stderr);
                }
                FUN_001402e0_0x1402e0(r, c, rt);
                if (log) {
                    std::fprintf(stderr, "[edo:1402e0] <- #%d v0=%d pc=0x%X\n",
                                 n, static_cast<int32_t>(getRegU32(c, 2)), c->pc);
                    std::fflush(stderr);
                }
            });
            runtime.replaceFunction(0x00122E38u, [](uint8_t *r, R5900Context *c, PS2Runtime *rt) {
                static int n = 0;
                const bool log = (++n <= 5);
                if (log) {
                    std::fprintf(stderr, "[edo:122e38] -> #%d a0=0x%X a1=%u a2=0x%X a3=0x%X\n",
                                 n, getRegU32(c, 4), getRegU32(c, 5), getRegU32(c, 6), getRegU32(c, 7));
                    std::fflush(stderr);
                }
                FUN_00122e38_0x122e38(r, c, rt);
                if (log) {
                    std::fprintf(stderr, "[edo:122e38] <- #%d v0=%d pc=0x%X\n",
                                 n, static_cast<int32_t>(getRegU32(c, 2)), c->pc);
                    std::fflush(stderr);
                }
            });
        }
    }
}

PS2_REGISTER_GAME_OVERRIDE("Naruto Shippuden: Ultimate Ninja 5 (PAL)", "SLES_556.05", kEntry, kElfCrc32, apply);

// Executor nativo dos microprogramas VU0 (compilação rápida em TU separado do vu1_recompiled.cpp).
#include "edo_vu0_native.inc"
