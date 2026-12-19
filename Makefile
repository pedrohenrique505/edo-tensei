JOBS ?= 2
PY ?= python3
AUDIT := tools/audit
PS2XTEST_BUILD := build/ps2xtest

.PHONY: check audit isa pine-test vu1 ps2xtest lockstep check-full ledgers

check: audit isa pine-test vu1

audit:
	$(PY) $(AUDIT)/binary_manifest.py check
	$(PY) $(AUDIT)/generated_stamp.py check
	$(PY) $(AUDIT)/function_coverage.py check
	$(PY) $(AUDIT)/override_ledger.py check
	$(PY) $(AUDIT)/check_ram_map.py
	$(PY) $(AUDIT)/check_no_drift.py

isa:
	EDO_JOBS=$(JOBS) tests/isa/run.sh --cases 2000

pine-test:
	$(PY) tools/oracle/test_pcsx2_pine.py

vu1:
	@if [ -f ghidra/export/vu1/entries.txt ]; then \
		cmake --build build --target edo-vu1-check -j$(JOBS) && build/edo-vu1-check ghidra/export/vu1; \
	else echo "vu1-check: skip, sem capturas em ghidra/export/vu1"; fi

ps2xtest:
	cmake -S external/PS2Recomp -B $(PS2XTEST_BUILD) -DCMAKE_BUILD_TYPE=Release \
		-DPS2X_BUILD_TEST=ON -DPS2X_BUILD_STUDIO=OFF \
		-DCMAKE_CXX_FLAGS="-march=x86-64-v3 -fno-strict-aliasing -ffp-contract=off"
	cmake --build $(PS2XTEST_BUILD) --target ps2x_tests -j$(JOBS)
	cd external/PS2Recomp/ps2xTest && $$(find $(CURDIR)/$(PS2XTEST_BUILD) -name ps2x_tests -type f -executable | head -1) 2>&1 \
		| $(PY) $(CURDIR)/$(AUDIT)/ps2xtest_gate.py

lockstep:
	tools/oracle/lockstep.sh determinism

check-full: check ps2xtest lockstep

ledgers:
	$(PY) $(AUDIT)/binary_manifest.py write
	$(PY) $(AUDIT)/generated_stamp.py write
	$(PY) $(AUDIT)/function_coverage.py write
	$(PY) $(AUDIT)/override_ledger.py write
