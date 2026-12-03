"""Unit tests for --parity-wr-store: parity slices aligned to register bytes and
the choice of fields that store the received write parity."""
import os

import pytest
from systemrdl import RDLCompiler

from peakrdl_regblock import RegblockExporter
from peakrdl_regblock.cpuif.axi4lite import AXI4Lite_Cpuif_flattened
from peakrdl_regblock.udps import ALL_UDPS

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _export(tmp_path, **kwargs):
    rdlc = RDLCompiler()
    for udp in ALL_UDPS:
        rdlc.register_udp(udp)
    rdlc.compile_file(os.path.join(REPO_ROOT, "hdl-src/regblock_udps.rdl"))
    rdlc.compile_file(os.path.join(REPO_ROOT, "tests/unit/parity_wr_store.rdl"))
    root = rdlc.elaborate()
    e = RegblockExporter()
    e.export(
        root, str(tmp_path),
        module_name="regblock", package_name="regblock_pkg",
        cpuif_cls=AXI4Lite_Cpuif_flattened,
        bytewise_parity=True, odd_parity=True, wr_path_parity=True,
        **kwargs
    )
    return e


def _slices(e):
    out = {}
    for (node, _byte, lo, hi, _pinj, _ferr) in e.ds.parity_bits:
        out.setdefault(node.inst_name, []).append((lo, hi))
    return out


def test_default_slices_are_bytes_of_the_field(tmp_path):
    s = _slices(_export(tmp_path))
    assert s["a"] == [(0, 3)]
    assert s["b"] == [(0, 7), (8, 15)]
    assert s["c"] == [(0, 3)]


def test_wr_store_slices_are_bytes_of_the_register(tmp_path):
    e = _export(tmp_path, parity_wr_store=True)
    s = _slices(e)
    assert s["a"] == [(0, 3)]
    # b is register bits [19:4]: [7:4], [15:8], [19:16]
    assert s["b"] == [(0, 3), (4, 11), (12, 15)]
    assert s["c"] == [(0, 3)]
    # field parity storage and the exported parity follow the slice count
    counts = {node.inst_name: n for (node, n, _f, _p) in e.ds.parity_fields}
    assert counts["b"] == 3


def test_wr_store_only_for_plain_software_writes(tmp_path):
    e = _export(tmp_path, parity_wr_store=True)
    from_bus = {node.inst_name: e.field_logic.stores_received_parity(node)
                for (node, _n, _f, _p) in e.ds.parity_fields}
    assert from_bus == {
        "a": True, "b": True, "c": True,
        "w1c": False, "hw_wr": False, "pulse": False, "plain": True,
    }


def test_wr_store_parity_comes_from_the_bus(tmp_path):
    _export(tmp_path, parity_wr_store=True)
    with open(os.path.join(str(tmp_path), "regblock.sv"), encoding="utf-8") as f:
        sv = f.read()
    # b[19:4]: first slice shares bus byte 0 with a[3:0], whose bits are folded out
    assert ("field_storage.unaligned.b.parity[0] <= decoded_wr_datachk[0] ^ "
            "(^(decoded_wr_data[7:0] & 8'h0f));") in sv
    assert "field_storage.unaligned.b.parity[1] <= decoded_wr_datachk[1];" in sv
    assert ("field_storage.unaligned.b.parity[2] <= decoded_wr_datachk[2] ^ "
            "(^(decoded_wr_data[23:16] & 8'hf0));") in sv
    # loaded on the write strobe of the register and the byte, not on load_next
    assert "if(decoded_reg_strb.unaligned && decoded_req_is_wr && decoded_wr_biten[8]) begin" in sv
    # a field with an on-write side effect keeps the parity of the value it stores
    assert "field_storage.side_effect.w1c.parity[0] <= ~^field_combo.side_effect.w1c.next[7:0];" in sv
    with open(os.path.join(str(tmp_path), "regblock_pkg.sv"), encoding="utf-8") as f:
        pkg = f.read()
    # fields in declaration order: a b c w1c hw_wr pulse plain -> bit 0 is a
    assert "localparam bit [6:0] PARITY_FROM_WR_BUS = 7'b1000111;" in pkg


def test_wr_store_requires_wr_path_and_bytewise(tmp_path):
    rdlc = RDLCompiler()
    for udp in ALL_UDPS:
        rdlc.register_udp(udp)
    rdlc.compile_file(os.path.join(REPO_ROOT, "hdl-src/regblock_udps.rdl"))
    rdlc.compile_file(os.path.join(REPO_ROOT, "tests/unit/parity_wr_store.rdl"))
    root = rdlc.elaborate()
    with pytest.raises(ValueError):
        RegblockExporter().export(
            root, str(tmp_path), module_name="regblock", package_name="regblock_pkg",
            cpuif_cls=AXI4Lite_Cpuif_flattened, bytewise_parity=True, parity_wr_store=True,
        )


def test_decode_check_ports_and_logic(tmp_path):
    _export(tmp_path, decode_check=True)
    with open(os.path.join(str(tmp_path), "regblock.sv"), encoding="utf-8") as f:
        sv = f.read()
    # two 32-bit registers at 0x0 and 0x4: a 3-bit address, one parity bit
    assert "input wire [0:0] s_axil_awaddrchk," in sv
    assert "input wire [0:0] s_axil_araddrchk," in sv
    assert "output logic [1:0] decode_error," in sv
    # the two low address bits the dispatch clears are folded out of the received parity
    assert "cpuif_addrchk = axil_awaddrchk ^ 1'(^axil_awaddr[1:0]);" in sv
    assert "decode_addrchk_calc[0] = ~^cpuif_addr[2:0];" in sv
    # second decoder and its comparison
    assert "decoded_reg_strb_lockstep.unaligned = cpuif_req_masked & (cpuif_addr == 3'h0);" in sv
    assert "err |= (decoded_reg_strb.side_effect != decoded_reg_strb_lockstep.side_effect);" in sv
    assert "assign decode_error = {decode_lockstep_err, decode_addr_parity_err};" in sv
    # the second decoder is a module of its own, instantiated under a name ending in _lockstep, and is emitted in front of the register block
    assert sv.index("module regblock_decode_lockstep #(") < sv.index("module regblock (")
    assert "parameter type decoded_reg_strb_t = logic" in sv
    assert ") u_decode_lockstep (" in sv
    assert sv.count("decoded_reg_strb_lockstep.unaligned = ") == 1
    assert sv.count("endmodule") == 2
    # both module headers start a line of their own (the header comment must not swallow them)
    assert "\nmodule regblock_decode_lockstep #(" in sv and "endmodule\n\nmodule regblock (" in sv


def test_decode_check_off_by_default(tmp_path):
    _export(tmp_path)
    with open(os.path.join(str(tmp_path), "regblock.sv"), encoding="utf-8") as f:
        sv = f.read()
    assert "decode_error" not in sv and "addrchk" not in sv
    assert "_decode_lockstep" not in sv and sv.count("endmodule") == 1
    # without the check the file is what the generator wrote before the option existed: the two
    # header comment lines, an empty line, the module header
    lines = sv.splitlines()
    assert lines[0].startswith("//") and lines[1].startswith("//")
    assert lines[2] == "" and lines[3].startswith("module regblock (")


def test_parity_rd_uses_stored_parity(tmp_path):
    _export(tmp_path, parity_wr_store=True, parity_rd=True)
    with open(os.path.join(str(tmp_path), "regblock.sv"), encoding="utf-8") as f:
        sv = f.read()
    assert "output logic [3:0] s_axil_rdatachk," in sv
    # b[19:4] occupies register bytes 0, 1 and 2: one stored parity bit for each
    assert "readback_par_var[0] ^= ~field_storage.unaligned.b.parity[0];" in sv
    assert "readback_par_var[1] ^= ~field_storage.unaligned.b.parity[1];" in sv
    assert "readback_par_var[2] ^= ~field_storage.unaligned.b.parity[2];" in sv
    # a[3:0] shares byte 0 with b
    assert "readback_par_var[0] ^= ~field_storage.unaligned.a.parity[0];" in sv
    assert "readback_datachk = ~readback_par_var;" in sv
    # the parity travels with the data through the response buffer
    assert "s_axil_rdatachk = axil_resp_buffer_rdatachk[" in sv


def test_parity_rd_requires_wr_store(tmp_path):
    with pytest.raises(ValueError):
        _export(tmp_path, parity_rd=True)
