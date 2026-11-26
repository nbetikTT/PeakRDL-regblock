from typing import TYPE_CHECKING, Optional

from systemrdl.walker import WalkerAction


from .forloop_generator import RDLForLoopGenerator

if TYPE_CHECKING:
    from .exporter import RegblockExporter, DesignState
    from systemrdl.node import FieldNode, AddressableNode, AddrmapNode, Node


def is_parity_excluded(node: 'Node') -> bool:
    """True if this node opts out of bytewise parity. A Reg-level
    `parity_exclude=true` propagates to all of its fields."""
    from systemrdl.node import FieldNode, RegNode
    if isinstance(node, (FieldNode, RegNode)) and node.get_property('parity_exclude', default=False):
        return True
    if isinstance(node, FieldNode):
        parent = node.parent
        if isinstance(parent, RegNode) and parent.get_property('parity_exclude', default=False):
            return True
    return False


def parity_slices(ds: 'DesignState', field: 'FieldNode') -> list:
    """Bit ranges (lo, hi), relative to the field's lsb, that the stored parity
    bits of `field` cover; one parity bit per range, in order.

    Default: bytes of the field, counted from its lsb.
    With parity_wr_store: bytes of the register. A field that does not start on
    a byte boundary then has a short first range, so that every parity bit
    belongs to exactly one byte of the write bus and can be taken from the
    parity received with that byte."""
    if ds.parity_wr_store:
        slices = []
        for reg_byte in range(field.low // 8, field.high // 8 + 1):
            lo = max(field.low, 8 * reg_byte) - field.low
            hi = min(field.high, 8 * reg_byte + 7) - field.low
            slices.append((lo, hi))
        return slices
    return [(8 * i, min(8 * i + 7, field.width - 1)) for i in range((field.width + 7) // 8)]


class ParityErrorReduceGenerator(RDLForLoopGenerator):
    def __init__(self, exp: 'RegblockExporter') -> None:
        super().__init__()
        self.exp = exp

    def get_implementation(self) -> str:
        content = self.get_content(self.exp.ds.top_node)
        if content is None:
            return ""
        return content

    def enter_AddressableComponent(self, node: 'AddressableNode') -> WalkerAction:
        super().enter_AddressableComponent(node)
        if node.external:
            return WalkerAction.SkipDescendants
        return WalkerAction.Continue

    def enter_Field(self, node: 'FieldNode') -> None:
        if node.get_property('paritycheck') and node.implements_storage:
            self.add_content(
                f"err |= {self.exp.field_logic.get_parity_error_identifier(node)};"
            )


class BytewiseParityModuleGenerator:
    """
    Emits the SV that lives in module_tmpl.sv when --parity-byte is on:
      - per-field error reducer (OR of mismatch bytes)
      - per-parity-bit one-hot inject decoder
      - sticky field_parity_error always_ff
    """

    def __init__(self, exp: 'RegblockExporter') -> None:
        self.exp = exp

    @property
    def ds(self) -> 'DesignState':
        return self.exp.ds

    def get_inject_decode(self) -> str:
        """Combinational decoder: drives field_combo.<path>.inject_hit[i] for each parity bit."""
        if not self.ds.has_bytewise_parity:
            return ""
        fl = self.exp.field_logic
        lines = []
        for (node, byte, _lo, _hi, pinj_idx, _ferr_idx) in self.ds.parity_bits:
            ident = fl.get_parity_byte_inject_hit_identifier(node, byte)
            lines.append(
                f"assign {ident} = parity_inject_strobe & "
                f"(parity_inject_sel == {pinj_idx});"
            )
        return "\n".join(lines)

    def get_field_error_reducers(self) -> str:
        """For each parity field, OR all its mismatch bytes into a single combinational signal."""
        if not self.ds.has_bytewise_parity:
            return ""
        fl = self.exp.field_logic
        lines = []
        for (node, byte_count, ferr_idx, _first_pinj) in self.ds.parity_fields:
            ident = parity_path_id(self.ds.top_node, node)
            mismatch_terms = " | ".join(
                fl.get_parity_byte_mismatch_identifier(node, b)
                for b in range(byte_count)
            )
            lines.append(f"logic field_parity_mismatch_{ident};")
            lines.append(f"assign field_parity_mismatch_{ident} = {mismatch_terms};")
        return "\n".join(lines)

    def get_comb_error_assign(self) -> str:
        """Combinational drive of each field_parity_error bit from its per-field
        mismatch reducer. Latching is centralized outside the regblock."""
        if not self.ds.has_bytewise_parity:
            return ""
        lines = []
        for (node, _bc, ferr_idx, _fp) in self.ds.parity_fields:
            ident = parity_path_id(self.ds.top_node, node)
            lines.append(
                f"assign field_parity_error[{ferr_idx}] = field_parity_mismatch_{ident};"
            )
        return "\n".join(lines)


class WritePathParityGenerator:
    """
    Emits the SV for --parity-wr-path: recompute byte parity over the decoded
    write data and byte-enables and compare against the parity that arrived
    with the transaction. Only strobed bytes are compared, and only while a
    write is being consumed, so idle cycles and unwritten bytes never flag.
    """

    def __init__(self, exp: 'RegblockExporter') -> None:
        self.exp = exp

    @property
    def ds(self) -> 'DesignState':
        return self.exp.ds

    def get_implementation(self) -> str:
        if not self.ds.wr_path_parity:
            return ""
        nb = self.exp.cpuif.wr_datachk_width
        ns = self.exp.cpuif.wr_strbchk_width
        inv = "~" if self.ds.odd_parity else ""
        lines = [
            f"logic [{nb - 1}:0] wr_path_strb;",
            f"logic [{nb - 1}:0] wr_path_biten_err;",
            f"logic [{nb - 1}:0] wr_path_datachk_calc;",
            f"logic [{ns - 1}:0] wr_path_strbchk_calc;",
            "always_comb begin",
            f"    for(int b=0; b<{nb}; b++) begin",
            "        wr_path_strb[b] = decoded_wr_biten[b*8];",
            "        // Byte-enables are a replicated strobe: any disagreeing bit is a fault",
            "        wr_path_biten_err[b] = (|decoded_wr_biten[b*8 +: 8]) & ~(&decoded_wr_biten[b*8 +: 8]);",
            f"        wr_path_datachk_calc[b] = {inv}^decoded_wr_data[b*8 +: 8];",
            "    end",
            f"    for(int s=0; s<{ns}; s++) begin",
            f"        wr_path_strbchk_calc[s] = {inv}^(8'(wr_path_strb >> (s*8)));",
            "    end",
            "end",
            "assign wr_path_parity_error = decoded_req & decoded_req_is_wr & (",
            "    (|(wr_path_strb & (wr_path_datachk_calc ^ decoded_wr_datachk)))",
            "    | (|wr_path_biten_err)",
            "    | (wr_path_strbchk_calc != decoded_wr_strbchk)",
            ");",
        ]
        return "\n".join(lines)


def parity_path_id(top_node: 'AddrmapNode', field: 'FieldNode', byte: Optional[int] = None) -> str:
    """Build an SV-legal identifier suffix from a field path, e.g.:

        r1.f1            -> 'R1_F1'
        r2[3].f1         -> 'R2_3_F1'
        r2[i0].f1, byte=2 -> 'R2_I0_F1_BYTE2'

    Used to construct FERR_IDX_<id> and PINJ_IDX_<id>_BYTE<i> localparam names.
    """
    from .utils import get_indexed_path
    path = get_indexed_path(top_node, field)
    # Replace `.`, `[`, `]` with `_`. Strip trailing `_`.
    sv_id = path.replace('.', '_').replace('[', '_').replace(']', '').upper()
    sv_id = sv_id.rstrip('_')
    if byte is not None:
        sv_id = f"{sv_id}_BYTE{byte}"
    return sv_id


class BytewiseParityPackageGenerator:
    """Emits the parity-related localparam declarations + comment table for the package."""

    def __init__(self, exp: 'RegblockExporter') -> None:
        self.exp = exp

    @property
    def ds(self) -> 'DesignState':
        return self.exp.ds

    def get_implementation(self) -> str:
        if not self.ds.has_bytewise_parity:
            return ""
        n_fields = len(self.ds.parity_fields)
        n_bits = len(self.ds.parity_bits)
        lines = [
            f"// Byte-wise parity enumeration (generated by --parity-byte)",
            f"localparam int N_PARITY_FIELDS = {n_fields};",
            f"localparam int N_PARITY_BITS   = {n_bits};",
            "",
            "// Per-field error indices into field_parity_error[]:",
        ]
        for (node, _bc, ferr_idx, _fp) in self.ds.parity_fields:
            name = parity_path_id(self.ds.top_node, node)
            lines.append(f"localparam int FERR_IDX_{name} = {ferr_idx};")
        lines.append("")
        lines.append("// Per-parity-bit injection indices into parity_inject_sel:")
        for (node, byte, lo, hi, pinj_idx, _ferr_idx) in self.ds.parity_bits:
            name = parity_path_id(self.ds.top_node, node, byte=byte)
            lines.append(
                f"localparam int PINJ_IDX_{name} = {pinj_idx};"
                f"  // covers field bits [{hi}:{lo}]"
            )
        if self.ds.parity_wr_store:
            fl = self.exp.field_logic
            bits = "".join(
                "1" if fl.stores_received_parity(node) else "0"
                for (node, _bc, _ferr_idx, _fp) in reversed(self.ds.parity_fields)
            )
            lines.append("")
            lines.append("// Source of each field's stored parity, indexed like field_parity_error[]")
            lines.append("// (generated by --parity-wr-store):")
            lines.append("//   1 = the byte parity received with the software write that stores the value")
            lines.append("//   0 = computed from the value being stored: the stored value is not the")
            lines.append("//       written one (hardware-written, on-write side effect, counter,")
            lines.append("//       single-pulse, write-buffered or msb0 field)")
            if n_fields > 0:
                lines.append(
                    f"localparam bit [{n_fields - 1}:0] PARITY_FROM_WR_BUS = {n_fields}'b{bits};"
                )
        lines.append("")
        lines.append(f"// Reverse mapping: which field does each parity bit belong to?")
        if n_bits > 0:
            entries = ", ".join(str(e[5]) for e in self.ds.parity_bits)
            lines.append(
                f"localparam int PINJ_TO_FERR [{n_bits}] = '{{{entries}}};"
            )
        else:
            lines.append("// (no parity bits — design is empty or only externals)")
        return "\n".join(lines)
