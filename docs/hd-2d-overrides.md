# Overrides de Artes/Texturas 2D em 16:9 HD

O port suporta substituir ilustrações 2D estáticas originalmente pintadas em 4:3 (tela de título, tela de seleção de idioma, logos iniciais, telas de loading e demais ilustrações fechadas) por imagens 16:9 HD (PNG/JPG/BMP/TGA) renderizadas nativamente pelo presenter Raylib, mantendo os elementos de interface do PS2 (logo, botões `New Game` / `Load Game`, cursor, textos e fades) em proporção 1:1 por cima.

## Diretórios pesquisados (ordem de prioridade)

1. `$EDO_HD_DIR` (se definida no ambiente)
2. `./mods/` (e `../mods/` quando executado a partir de `game/`)
3. `./assets/hd/` (e `../assets/hd/` quando executado a partir de `game/`)

O primeiro arquivo encontrado para cada ID de tela ou hash vence. Quando nenhum arquivo HD está presente, o port mantém automaticamente o comportamento padrão (`ZoomCover` na tela de título e 16:9 nos menus) sem custo de CPU/GPU.

## Convenções de nome

### Por ID de tela

| Arquivo | Tela | Modo | Comportamento |
|---|---|---|---|
| `title_bg.png` | Tela de título (`gameState == 3`) | `Underlay` | Oculta o plano 3D CCS e os tiles 4:3 de fundo; mantém logo, `Press Start`, `New Game` / `Load Game`, cursor e textos em 1:1 por cima. |
| `language_bg.png` | Tela de seleção de idioma (`langObj != 0`) | `Underlay` | Oculta o fundo 4:3 e a arte lateral; mantém opções de idioma, cursor e textos em 1:1 por cima. |
| `intro_logo.png` ou `logo_0.png`, `logo_1.png`, ... | Logos iniciais / splash (`gameState == 2`) | `Underlay` | Substitui as telas iniciais de logo; preserva fades e overlays. |
| `loading_bg.png` | Telas de loading | `Underlay` | Substitui a ilustração de fundo mantendo indicadores/textos por cima. |

### Por hash de textura VRAM (FNV-1a 64-bit)

Qualquer textura 2D estática do jogo pode ser substituída diretamente pelo hash FNV-1a de 64 bits (16 dígitos hexadecimais minúsculos):

- `tex_<hash>.png` (ou `<hash>.png`) — modo `Underlay`: substitui o sprite 2D correspondente e compõe o restante da UI PS2 por cima.
- `tex_<hash>_bg.png` — modo `Underlay` explícito.
- `tex_<hash>_replace.png` — modo `Replace`: desenha apenas o PNG 16:9 em tela cheia com fades por cima.

## Extraindo os assets originais (`EDO_HD_DUMP=1`)

Para obter as texturas 2D originais decodificadas da VRAM do PS2 e referências de tela em 4:3 (prontas para upscaling e extensão para 16:9 HD):

```bash
EDO_ASPECT=4:3 EDO_HD_DUMP=1 ./tools/run_edo.sh
```

Os arquivos são salvos automaticamente em `assets/hd/_dump/` (ou em `$EDO_HD_DUMP_DIR`):

- `tex_<hash>_<tela>_<LxA>.png` — textura 2D original decodificada (com CLUT e alpha do PS2). Para substituí-la, salve sua versão HD como `assets/hd/tex_<hash>.png`.
- `screen_<tela>.png` — captura limpa de referência da tela inteira (ex.: `screen_language.png`, `screen_title.png`, `screen_intro_logo_0.png`) para montar `title_bg.png`, `language_bg.png`, etc.

## Descobrindo hashes de textura

Execute o jogo com `EDO_HD_LOG_HASHES=1` para registrar no `stderr` cada textura 2D grande desenhada por tela:

```bash
EDO_HD_LOG_HASHES=1 ./tools/run_edo.sh
```

Exemplo de saída:

```text
[edo:hd] tex hash=7e879aa1ff28ddd7 screen=language tbp0=0x3C00 tex=512x512 rect=(0.0,0.0)-(512.0,384.0) -> tex_7e879aa1ff28ddd7.png
```

## Variáveis de ambiente

- `EDO_HD_ASSETS=0` — desativa todos os overrides HD (volta ao fallback padrão).
- `EDO_HD_DIR=/caminho/para/pack` — adiciona um diretório prioritário para carregar artes 16:9 HD.
- `EDO_HD_LOG_HASHES=1` — ativa o log de hashes de texturas 2D em `stderr`.
- `EDO_HD_DUMP=1` — exporta texturas 2D originais e capturas de tela em PNG.
- `EDO_HD_DUMP_DIR=/caminho` — diretório de saída do dump (padrão: `assets/hd/_dump/`).

## Como funciona a composição

1. `runtime/overrides/edo_hd_assets.h` descobre e indexa os arquivos HD na inicialização.
2. `runtime/parallel_gs/edo_parallel_gs.cpp` calcula hashes FNV-1a por `TBP0` (tabela lock-free de 16.384 blocos) nos uploads para VRAM e preserva o canal alpha do framebuffer `PSMCT32` no scanout apenas quando há um `Underlay` HD ativo.
3. `runtime/overrides/edo_overrides.cpp` identifica a tela atual (e/ou o hash da textura em `spr + 0xD8`), suprime a camada 4:3 substituída, encaminha fades fullscreen ao presenter e mantém os sprites de UI em 1:1.
4. `external/PS2Recomp/ps2xRuntime/src/lib/ps2_runtime.cpp` (patch `0086-ps2xRuntime-hd-2d-override-presenter.patch`) carrega os PNGs sob demanda em cache de `Texture2D` Raylib e compõe `ps2.rgb + hd.rgb * (1.0 - clamp(ps2.a * 255/128, 0, 1))` em 16:9 nativo.
