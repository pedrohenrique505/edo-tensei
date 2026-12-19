# Verificação 1:1

O jogo roda como tradução estática do binário original. Todo valor esperado vem do binário rodando num oráculo independente: Unicorn para instruções, vetores de hardware para a FPU (`ps2xTest`), PCSX2 via PINE para estado de jogo, ou outra execução do próprio runtime para determinismo e A/B.

## Ledgers (`docs/`)

| Arquivo | Prova | Regravar |
| --- | --- | --- |
| `binary-manifest.json` | SHA-256 do ELF, `SYSTEM.CNF` e overlays; layout `PT_LOAD`; commits pinados do `PS2Recomp`, do `paraLLEl-GS` e hash da série de patches | `tools/audit/binary_manifest.py write` |
| `generated-stamp.json` | Saída do lifter intacta desde a última geração | `tools/audit/generated_stamp.py write`, só logo após regenerar |
| `function-map.json` | Cada palavra de `[início..fim)` de cada função do CSV aparece no `.cpp` gerado e bate com o ELF; delay slots são aceitos após branch/jump | `tools/audit/function_coverage.py write` |
| `override-ledger.json` | Cada endereço em `replaceFunction`/`registerFunction`/`sdkHandlers()`/`edo_sdk_bindings.inc` é início de função do CSV (ou janela de 16 bytes) com FNV-1a dos bytes originais | `tools/audit/override_ledger.py write`, que também regrava `runtime/overrides/edo_override_guards.inc` |
| `ram-map.json` | Cada campo cita instruções reais (palavra conferida no binário, load/store com o imm16 do offset) | à mão, validado por `tools/audit/check_ram_map.py` |

Overrides novos falham o `make audit` até entrarem no ledger. Revise o diff do ledger: ele mostra a função e o hash que o override substitui. Em runtime, `verifyOverrideGuards` aborta se os bytes do ELF carregado divergirem.

## Anti-drift (`tools/audit/check_no_drift.py`)

- Em `runtime/overrides` e `runtime/debug`, relógio do host e integração por delta só entram como diagnóstico, registrados com justificativa e teto em `tools/audit/drift-allowlist.json`. A contagem é uma catraca: subir falha, cair pede reduzir o teto.
- RNG do host não entra em nenhum lugar de `runtime/`, `tools/` ou `tests/`.
- Flags de matemática rápida (`-ffast-math`, `-Ofast`) ficam fora; o build usa `-fno-strict-aliasing -ffp-contract=off` porque a FPU do EE arredonda cada operação e o FMA do x86-64-v3 fundiria `MUL.S`+`ADD.S`.
- Todo `ra == 0x...` precisa apontar para depois de um `JAL`/`JALR` real no ELF ou overlay.
- Código gerado fica fora do git e muda só por regeneração, patch numerado em `patches/ps2recomp/` ou override verificado.

## Oráculos

- **ISA:** `tests/isa/run.sh` traduz palavras aleatórias com o `CodeGenerator` do PS2Recomp e compara com o Unicorn MIPS64. Cobertura e exclusões ficam em `tests/isa/isa_fuzz.py`.
- **MMI de multiplicação:** o Unicorn não tem as MMI do R5900. `tests/isa/mmi_hw.py` compara `PMADDH`, `PMSUBH`, `PMULTH`, `PMTHI`, `PMTLO` (rd, HI/LO e HI1/LO1) e o `rd` de `PHMADH`/`PHMSBH` com os vetores medidos em PS2 real do `ps2autotests`. As variantes de word (`PMADDW`, `PMULTW`, `PDIVW`...) ainda não têm cobertura e o jogo não as usa.
- **FPU e runtime:** `make ps2xtest` roda o `ps2xTest` do PS2Recomp com a nossa série de patches: 453/453, inclusive os vetores de FPU medidos em PS2 real (`ps2_float_hw_vectors.inc`). Quando o teste do upstream divergia do hardware, o oráculo decidiu: `ps2autotests` (retorno de `SuspendThread`/`ResumeThread`/`WakeupThread` e suspensão aninhada), `analyzeBranchVI` do PCSX2 (branch com stall lê o VI já gravado) e a regra de DIRECT do VIF (a continuação de imagem chega por outro DIRECT). `tools/audit/ps2xtest-known-failures.txt` fica vazio; o gate falha em qualquer falha nova.
- **VU1 preciso × rápido:** a biblioteca é precisa por padrão (writeback de 4 ciclos, flags do FMAC, stores e relógio ciclo a ciclo). `PS2X_VU1_FAST=1` liga o loop funcional e os atalhos de escrita imediata; `tools/run_edo.sh` exporta esse padrão para manter o FPS do jogo. Para medir a troca: `tools/oracle/lockstep.sh ab PS2X_VU1_FAST=0`. No boot os dois modos deixam a RAM idêntica por 600 frames; a luta ainda não foi comparada.
- **VU1 nativa:** `make vu1` roda cada rotina gerada por `tools/gen_vu1_native.py` e o interpretador preciso com as mesmas entradas capturadas do jogo, e compara registradores, VU1 Data RAM e bytes GIF. MAC, status e clip finais não são comparados.
- **Trace de estado:** `EDO_VERIFY=N` grava em `EDO_VERIFY_OUT` (padrão `edo-verify.jsonl`) uma linha a cada N chamadas de `sceGsSwapDBuff` (flip do loop principal; outro binding SDK via `EDO_VERIFY_AT=0xADDR`) na thread do jogo: hash dos GPRs callee-saved, hash de cada 1 MiB da RDRAM e os campos de `EDO_VERIFY_WATCH=nome=0xADDR:tamanho,...`. `EDO_VERIFY_FRAMES` encerra após N frames.
- **Comparação:** `tools/oracle/compare_traces.py esperado.jsonl obtido.jsonl` falha no primeiro frame e campo divergente e nomeia a faixa de RDRAM. `--ignore-regions` exclui faixas, `--fields-only` compara só campos e `--key-field` alinha pelo contador de frames do jogo.
- **Determinismo e A/B:** `tools/oracle/lockstep.sh determinism` roda o mesmo replay de pad (`DRA2_PAD_CLOCK=vsync`, `EDO_GS_SYNC=1`) duas vezes. `tools/oracle/lockstep.sh ab VAR=VALOR` roda com e sem a melhoria. Uma melhoria de apresentação desligada ou ligada deixa a simulação bit a bit idêntica. Linha de base medida em 2026-12-16: 300 frames de boot sem input, duas execuções com `EDO_GS_SYNC=1`, GPRs e as 32 regiões da RDRAM idênticas. Com o pad da Luta Livre (200 frames, 2026-12-18), a região 31 (`0x01F00000`) oscila em 1 a 3 frames isolados em 6 de 8 execuções, com e sem o patch 0088; GPRs, VBlank e as outras 31 regiões ficam idênticos. A causa ainda não foi investigada.
- **PCSX2:** sem tocar em `~/.config/PCSX2`, copie a pasta para um diretório temporário, ligue `EnablePINE = true` na cópia, ajuste `Bios` para caminho absoluto e rode `XDG_CONFIG_HOME=<cópia> pcsx2.AppImage -batch -fastboot -nogui -- game/disc.iso`. `tools/oracle/pcsx2_pine.py --out ref.jsonl` espera o jogo, amostra todos os campos de `ram-map.json` (inclusive via ponteiro) e usa `game.frame` como chave. Compare com o trace do runtime gravado com `EDO_VERIFY_WATCH="$(tools/oracle/pcsx2_pine.py --out /dev/null --print-watch)"` usando `--fields-only --key-field game.frame --start 1`: o frame 0 do PCSX2 é amostrado antes do `srand`. Linha de base medida em 2026-12-16: 599 frames de boot idênticos.

## Gates

- `make check`: auditorias, fuzz de ISA e teste offline do PINE. Roda sem o jogo instalado (as auditorias imprimem `skip`).
- `make check-full`: soma `ps2xTest` e o determinismo em lockstep (precisa do build; sem `.cache/luta-livre/pad.txt` compara o boot sem input).
- `JOBS=2` é o padrão; a máquina de desenvolvimento tem 8 GB.
