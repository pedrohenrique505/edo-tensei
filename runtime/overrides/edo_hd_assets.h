#pragma once
// Sistema de override de artes/texturas 2D em 16:9 HD (Issue #13).
//
// Procura PNGs/JPGs em ordem de prioridade:
//   1. $EDO_HD_DIR (se definido)
//   2. ./mods e ../mods
//   3. ./assets/hd e ../assets/hd
//
// Convenções de nome:
//   Por ID de tela:
//     title_bg.png        -> fundo da tela de título (mantém logo/botões 1:1 por cima)
//     language_bg.png     -> fundo da tela de seleção de idioma (mantém opções 1:1 por cima)
//     intro_logo.png      -> tela de logos iniciais (ou logo_0.png, logo_1.png, ...)
//     loading_bg.png      -> tela de loading
//   Por hash de textura VRAM (FNV-1a 64-bit, 16 hex minúsculos):
//     tex_<hash>.png          -> underlay 16:9 HD (mantém UI/texto por cima)
//     tex_<hash>_bg.png       -> underlay 16:9 HD explícito
//     tex_<hash>_replace.png  -> substituição cheia 16:9 HD (apenas fade por cima)
//     <hash>.png              -> alias para tex_<hash>.png
//
// Variáveis de ambiente:
//   EDO_HD_ASSETS=0      desativa overrides HD (fallback para ZoomCover / 4:3)
//   EDO_HD_DIR=<path>    diretório prioritário para artes 16:9 HD
//   EDO_HD_LOG_HASHES=1  registra no stderr os hashes das texturas 2D ativas por tela
//   EDO_HD_DUMP=1        exporta texturas 2D originais e referências de tela em PNG
//   EDO_HD_DUMP_DIR=...  diretório de saída do dump (padrão: assets/hd/_dump)

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace edo_hd
{
    enum class ScreenId : int
    {
        None = 0,
        Title = 1,
        Language = 2,
        IntroLogo = 3,
        Loading = 4,
    };

    // Deve coincidir com EdoHdLayerMode em ps2_runtime.cpp.
    enum class LayerMode : int
    {
        None = 0,
        Underlay = 1,
        Replace = 2,
    };

    struct AssetOverride
    {
        std::string path;
        LayerMode mode = LayerMode::Underlay;
    };

    inline const char *screenIdName(ScreenId id)
    {
        switch (id)
        {
        case ScreenId::Title:
            return "title";
        case ScreenId::Language:
            return "language";
        case ScreenId::IntroLogo:
            return "intro_logo";
        case ScreenId::Loading:
            return "loading";
        default:
            return "none";
        }
    }

    inline bool parseHex64(const std::string &s, uint64_t &out)
    {
        if (s.size() != 16)
        {
            return false;
        }
        uint64_t val = 0;
        for (char c : s)
        {
            val <<= 4;
            if (c >= '0' && c <= '9')
            {
                val |= static_cast<uint64_t>(c - '0');
            }
            else if (c >= 'a' && c <= 'f')
            {
                val |= static_cast<uint64_t>(c - 'a' + 10);
            }
            else if (c >= 'A' && c <= 'F')
            {
                val |= static_cast<uint64_t>(c - 'A' + 10);
            }
            else
            {
                return false;
            }
        }
        out = val;
        return true;
    }

    inline std::string toLowerAscii(std::string s)
    {
        for (char &c : s)
        {
            c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        }
        return s;
    }

    class AssetRegistry
    {
    public:
        static AssetRegistry &instance()
        {
            static AssetRegistry reg;
            return reg;
        }

        bool isEnabled() const { return m_enabled; }
        bool isLogHashesEnabled() const { return m_logHashes; }
        bool isDumpEnabled() const { return m_dumpEnabled; }
        const std::filesystem::path &dumpDir() const { return m_dumpDir; }
        bool hasAnyAssets() const { return m_enabled && m_hasAnyAssets; }

        bool claimTextureDump(uint64_t hash)
        {
            if (!m_dumpEnabled || hash == 0u)
            {
                return false;
            }
            std::lock_guard<std::mutex> lk(m_logMutex);
            return m_dumpedHashes.insert(hash).second;
        }

        bool claimScreenDump(const std::string &screenKey)
        {
            if (!m_dumpEnabled || screenKey.empty())
            {
                return false;
            }
            std::lock_guard<std::mutex> lk(m_logMutex);
            return m_dumpedScreens.insert(screenKey).second;
        }

        const AssetOverride *findByScreen(ScreenId id, int subIndex = -1) const
        {
            if (!m_enabled || id == ScreenId::None)
            {
                return nullptr;
            }
            if (id == ScreenId::IntroLogo && subIndex >= 0)
            {
                const auto it = m_logoByIndex.find(subIndex);
                if (it != m_logoByIndex.end())
                {
                    return &it->second;
                }
            }
            const auto it = m_byScreen.find(static_cast<int>(id));
            return (it != m_byScreen.end()) ? &it->second : nullptr;
        }

        const AssetOverride *findByHash(uint64_t hash) const
        {
            if (!m_enabled || hash == 0u || m_byHash.empty())
            {
                return nullptr;
            }
            const auto it = m_byHash.find(hash);
            return (it != m_byHash.end()) ? &it->second : nullptr;
        }

        void logDiscoveredHash(const char *screenName, uint64_t hash, uint32_t tbp0,
                               uint32_t texW, uint32_t texH, float left, float top,
                               float right, float bottom)
        {
            if (!m_logHashes || hash == 0u)
            {
                return;
            }
            std::lock_guard<std::mutex> lk(m_logMutex);
            const std::string key = std::string(screenName ? screenName : "unknown") + ":" +
                                    std::to_string(hash);
            if (!m_loggedKeys.insert(key).second)
            {
                return;
            }
            std::fprintf(stderr,
                         "[edo:hd] tex hash=%016llx screen=%s tbp0=0x%X tex=%ux%u rect=(%.1f,%.1f)-(%.1f,%.1f) -> tex_%016llx.png\n",
                         static_cast<unsigned long long>(hash),
                         screenName ? screenName : "unknown",
                         tbp0, texW, texH, left, top, right, bottom,
                         static_cast<unsigned long long>(hash));
            std::fflush(stderr);
        }

        void reload()
        {
            m_byScreen.clear();
            m_logoByIndex.clear();
            m_byHash.clear();
            m_hasAnyAssets = false;
            if (!m_enabled)
            {
                return;
            }

            std::vector<std::filesystem::path> dirs;
            if (const char *envDir = std::getenv("EDO_HD_DIR"); envDir && *envDir)
            {
                dirs.emplace_back(envDir);
            }
            dirs.emplace_back("mods");
            dirs.emplace_back("../mods");
            dirs.emplace_back("assets/hd");
            dirs.emplace_back("../assets/hd");

            std::unordered_set<std::string> visitedDirs;
            for (const auto &dir : dirs)
            {
                std::error_code ec;
                if (!std::filesystem::exists(dir, ec) || !std::filesystem::is_directory(dir, ec))
                {
                    continue;
                }
                const auto canonicalDir = std::filesystem::weakly_canonical(dir, ec);
                const std::string dirKey = ec ? dir.string() : canonicalDir.string();
                if (!visitedDirs.insert(dirKey).second)
                {
                    continue;
                }
                scanDirectory(dir);
            }

            m_hasAnyAssets = !m_byScreen.empty() || !m_logoByIndex.empty() || !m_byHash.empty();
            if (m_hasAnyAssets)
            {
                std::fprintf(stderr,
                             "[edo:hd] overrides carregados: screens=%zu logos=%zu hashes=%zu\n",
                             m_byScreen.size(), m_logoByIndex.size(), m_byHash.size());
                std::fflush(stderr);
            }
        }

    private:
        AssetRegistry()
        {
            if (const char *v = std::getenv("EDO_HD_ASSETS"); v && *v && *v == '0')
            {
                m_enabled = false;
            }
            if (const char *v = std::getenv("EDO_HD_LOG_HASHES"); v && *v && *v != '0')
            {
                m_logHashes = true;
            }
            if (const char *v = std::getenv("EDO_HD_DUMP"); v && *v && *v != '0')
            {
                m_dumpEnabled = true;
                if (const char *d = std::getenv("EDO_HD_DUMP_DIR"); d && *d)
                {
                    m_dumpDir = std::filesystem::path(d);
                }
                else
                {
                    std::error_code ec;
                    if (std::filesystem::exists("../CMakeLists.txt", ec))
                    {
                        m_dumpDir = std::filesystem::path("../assets/hd/_dump");
                    }
                    else
                    {
                        m_dumpDir = std::filesystem::path("assets/hd/_dump");
                    }
                }
                std::error_code ec;
                std::filesystem::create_directories(m_dumpDir, ec);
                std::fprintf(stderr, "[edo:hd] dump ativo em %s\n", m_dumpDir.string().c_str());
                std::fflush(stderr);
            }
            reload();
        }

        static bool isSupportedImageExt(const std::string &extLower)
        {
            return extLower == ".png" || extLower == ".jpg" || extLower == ".jpeg" ||
                   extLower == ".bmp" || extLower == ".tga";
        }

        void registerScreenIfUnset(ScreenId id, const std::string &path, LayerMode mode)
        {
            const int key = static_cast<int>(id);
            if (m_byScreen.find(key) == m_byScreen.end())
            {
                m_byScreen.emplace(key, AssetOverride{path, mode});
            }
        }

        void registerLogoIfUnset(int idx, const std::string &path, LayerMode mode)
        {
            if (m_logoByIndex.find(idx) == m_logoByIndex.end())
            {
                m_logoByIndex.emplace(idx, AssetOverride{path, mode});
            }
        }

        void registerHashIfUnset(uint64_t hash, const std::string &path, LayerMode mode)
        {
            if (m_byHash.find(hash) == m_byHash.end())
            {
                m_byHash.emplace(hash, AssetOverride{path, mode});
            }
        }

        void scanDirectory(const std::filesystem::path &dir)
        {
            std::error_code ec;
            std::vector<std::filesystem::path> files;
            for (const auto &entry : std::filesystem::directory_iterator(dir, ec))
            {
                if (ec || !entry.is_regular_file(ec))
                {
                    continue;
                }
                files.push_back(entry.path());
            }
            std::sort(files.begin(), files.end());

            for (const auto &file : files)
            {
                const std::string ext = toLowerAscii(file.extension().string());
                if (!isSupportedImageExt(ext))
                {
                    continue;
                }
                const std::string stem = toLowerAscii(file.stem().string());
                const std::string fullPath = std::filesystem::weakly_canonical(file, ec).string();
                const std::string resolved = ec ? file.string() : fullPath;

                if (stem == "title_bg" || stem == "title")
                {
                    registerScreenIfUnset(ScreenId::Title, resolved, LayerMode::Underlay);
                    continue;
                }
                if (stem == "language_bg" || stem == "language" || stem == "lang_bg")
                {
                    registerScreenIfUnset(ScreenId::Language, resolved, LayerMode::Underlay);
                    continue;
                }
                if (stem == "loading_bg" || stem == "loading")
                {
                    registerScreenIfUnset(ScreenId::Loading, resolved, LayerMode::Underlay);
                    continue;
                }
                if (stem == "intro_logo" || stem == "logo" || stem == "splash")
                {
                    registerScreenIfUnset(ScreenId::IntroLogo, resolved, LayerMode::Underlay);
                    continue;
                }
                if (stem.rfind("logo_", 0) == 0 && stem.size() > 5)
                {
                    const std::string numStr = stem.substr(5);
                    bool allDigits = !numStr.empty();
                    for (char c : numStr)
                    {
                        if (!std::isdigit(static_cast<unsigned char>(c)))
                        {
                            allDigits = false;
                            break;
                        }
                    }
                    if (allDigits)
                    {
                        const int idx = std::atoi(numStr.c_str());
                        registerLogoIfUnset(idx, resolved, LayerMode::Underlay);
                        continue;
                    }
                }

                // Hash de textura: tex_<16hex>[_bg|_replace] ou <16hex>[_bg|_replace]
                std::string token = stem;
                LayerMode mode = LayerMode::Underlay;
                if (token.size() > 8 && token.substr(token.size() - 8) == "_replace")
                {
                    mode = LayerMode::Replace;
                    token.resize(token.size() - 8);
                }
                else if (token.size() > 3 && token.substr(token.size() - 3) == "_bg")
                {
                    mode = LayerMode::Underlay;
                    token.resize(token.size() - 3);
                }
                if (token.rfind("tex_", 0) == 0)
                {
                    token = token.substr(4);
                }
                uint64_t hash = 0;
                if (parseHex64(token, hash) && hash != 0u)
                {
                    registerHashIfUnset(hash, resolved, mode);
                }
            }
        }

        bool m_enabled = true;
        bool m_logHashes = false;
        bool m_dumpEnabled = false;
        bool m_hasAnyAssets = false;
        std::filesystem::path m_dumpDir;
        std::unordered_map<int, AssetOverride> m_byScreen;
        std::unordered_map<int, AssetOverride> m_logoByIndex;
        std::unordered_map<uint64_t, AssetOverride> m_byHash;
        std::mutex m_logMutex;
        std::unordered_set<std::string> m_loggedKeys;
        std::unordered_set<uint64_t> m_dumpedHashes;
        std::unordered_set<std::string> m_dumpedScreens;
    };
} // namespace edo_hd
