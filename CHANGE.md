# Changes

## Parity protection
- Added `--odd-parity` flag: emit odd parity instead of even.
- Added `--parity-byte` flag: byte-wise per-field parity storage with continuous comparator,
  per-field sticky error vector output, transient single-bit injection port for self-test,
  and a shared `error_clear_i` input to clear all sticky error bits.
- Existing `paritycheck` RDL property continues to work unchanged when `--parity-byte` is not set.
- Added `--parity-wr-path` flag (flattened AXI4-Lite only): adds AXI5-style `s_axil_wdatachk` /
  `s_axil_wstrbchk` inputs, carries the received write parity alongside the registered write data
  into the decode stage, and recomputes-and-compares it against the write data and byte-enables
  for strobed bytes while a write is consumed. Mismatches drive the combinational
  `wr_path_parity_error` output. External registers gain `hwif_out.<reg>.wr_datachk` (per-byte
  parity of `wr_data`); external blocks gain `wr_datachk` and `wr_strbchk`. Polarity follows
  `--odd-parity`.
- Added `--parity-export` flag (requires `--parity-byte`): every parity-protected field with a
  value output also gets `hwif_out.<field>.parity`, the stored per-byte parity of `value`, so a
  consumer can re-check the value at its point of use instead of trusting the wire.
- Added `--parity-wr-store` flag (requires `--parity-byte` and `--parity-wr-path`): a field whose
  only way of changing is a plain software write stores the byte parity received with that write
  instead of the parity recomputed from the value being stored, so a fault between the write bus
  and the storage (next-value logic, load enable) shows as a stored-parity mismatch. The parity is
  loaded on the decoded write strobe of the register and the byte, not on the field's `load_next`.
  Stored parity bits are aligned to the bytes of the register instead of the bytes of the field,
  which changes the width and meaning of `parity` in `hwif_out` and the `PINJ_IDX_*` enumeration
  for fields that do not start on a byte boundary. Fields whose stored value is not the written
  one keep computed parity; `PARITY_FROM_WR_BUS` in the generated package tells the two apart.
- Added `--decode-check` flag (AXI4-Lite flat only): adds `s_axil_awaddrchk`/`s_axil_araddrchk`
  inputs (one parity bit per byte of the address port, bits above its width taken as zero),
  carries the received address parity with the address to the decoder and checks it against the
  address the decoder uses; the register strobes are also produced by a second decoder and
  compared. `decode_error[0]` reports an address parity mismatch, `decode_error[1]` a disagreement
  between the two decoders. Polarity follows `--odd-parity`.
- Added `--parity-rd` flag (requires `--parity-wr-store`, AXI4-Lite flat only): the read-data
  parity is generated inside the regblock and leaves on `s_axil_rdatachk`, one bit per data byte.
  For a field that keeps byte-wise parity it is taken from the stored parity, not from the data
  leaving the read mux, and it travels with the data through the response buffer, so a fault on
  the way out reaches the requester as a parity error. Bits without stored parity (hardware-driven
  values, parity-excluded and msb0 fields, external, wide and buffered registers) are covered by
  parity computed from the read data. Not available together with read fan-in retiming.
