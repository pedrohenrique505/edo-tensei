# Setup local do Edo Tensei

Extraia a ISO PAL v1.00 para `game/` e aponte `game/disc.iso` para a imagem original. O `SYSTEM.CNF` deve indicar `SLES_556.05` em `BOOT2`. Use o Ghidra com a extensão Emotion Engine Reloaded da mesma versão. Se instalado fora de `/opt/ghidra`, defina `GHIDRA_HOME`.

```bash
git clone https://github.com/ran-j/PS2Recomp.git external/PS2Recomp
git -C external/PS2Recomp switch --detach e5636981a1c9de368f6b71e819c3dc188dfedbf4
tools/apply_upstream_patches.sh

cmake -S external/PS2Recomp -B external/PS2Recomp/out/build \
  -DCMAKE_BUILD_TYPE=Release -DPS2X_BUILD_RUNTIME=OFF \
  -DPS2X_BUILD_STUDIO=OFF -DPS2X_BUILD_TEST=OFF
cmake --build external/PS2Recomp/out/build --target ps2_recomp ps2_analyzer

tools/ghidra_export.sh
external/PS2Recomp/out/build/ps2xRecomp/ps2_recomp ghidra/export/SLES_556.05.toml
python3 tools/recomp_ctors.py
tools/audit/generated_stamp.py write
```

Nunca edite o código gerado à mão: `make check` compara a saída com `docs/generated-stamp.json`. Mudanças no código traduzido entram por patch no `PS2Recomp` ou por override verificado em `runtime/overrides/`.

Abra `ghidra/headless/EdoTensei_pal.gpr` para inspecionar a análise usada pela recompilação. O CSV e o TOML ficam em `ghidra/export/`, e o C++ principal é gerado em `ghidra/export/output/`.

O build padrão usa Vulkan e espera o paraLLEl-GS com os submódulos em `.cache/parallel-gs-source`. `EDO_PARALLEL_GS_SOURCE` aceita outro checkout. Para validar o build com o renderizador de CPU, passe `-DEDO_ENABLE_PARALLEL_GS=OFF`.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DEDO_GENERATED_DIR="$PWD/ghidra/export/output"
cmake --build build --target edo-tensei
tools/run_edo.sh
```

Para preparar os overlays de ADV, BTL e ETC, rode `tools/export_overlays.sh`, `python3 tools/recomp_overlays.py` e `tools/audit/generated_stamp.py write` antes de configurar o build.

## Capturar a VU1

O build traduz para C++ as rotinas da VU1 capturadas em `ghidra/export/vu1/`. Sem as capturas, a VU1 roda no interpretador: cerca de 19 FPS no menu principal e 5 na luta, contra 60 e 30 com as rotinas nativas. O CMake avisa quando elas faltam.

```bash
mkdir -p ghidra/export/vu1
EDO_DUMP_VU1_DIR="$PWD/ghidra/export/vu1" tools/run_edo.sh
cmake --build build --target edo-tensei
make vu1
```

Na primeira captura, rode `cmake -S . -B build` antes do build. Jogue pelas telas que interessam: só entra o que for executado. Capturas novas somam às existentes. Durante o jogo, `[edo-vu1] sem rotina nativa` no log indica uma rotina que ainda falta capturar.

Cada função gerada cobre os pares alcançáveis a partir de um PC de entrada, e o despacho compara esses pares com a VU1 Code RAM. Duas imagens que diferem só em código não executado usam a mesma função.
