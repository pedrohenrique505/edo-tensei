// Classifica o trecho de dados do ELF PAL antes da análise automática.
//@category PS2

import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.mem.MemoryBlock;

public class SetMainCodeRange extends GhidraScript {
    @Override
    public void run() throws Exception {
        Address codeStart = toAddr(0x00100000L);
        Address dataStart = toAddr(0x003D5700L);
        Memory memory = currentProgram.getMemory();
        MemoryBlock code = memory.getBlock(codeStart);
        if (code == null || !code.getStart().equals(codeStart) ||
                !code.isInitialized() || !code.isExecute() || !code.contains(dataStart)) {
            throw new IllegalStateException("Segmento principal inesperado para SLES_556.05");
        }

        memory.split(code, dataStart);
        MemoryBlock data = memory.getBlock(dataStart);
        data.setExecute(false);
    }
}
