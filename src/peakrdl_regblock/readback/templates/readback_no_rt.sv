always_comb begin
    automatic logic [{{cpuif.data_width-1}}:0] readback_data_var;
    {%- if ds.parity_rd %}
    // even parity of each read-data byte, accumulated over the fields read
    automatic logic [{{cpuif.data_width_bytes-1}}:0] readback_par_var;
    readback_par_var = '0;
    {%- endif %}
    readback_data_var = '0;
    {{readback_mux|indent}}
    readback_data = readback_data_var;
    {%- if ds.parity_rd %}
    readback_datachk = {% if ds.odd_parity %}~{% endif %}readback_par_var;
    {%- endif %}

    {%- if ds.has_external_addressable %}
    readback_done = decoded_req & ~decoded_req_is_wr & ~decoded_req_is_external;
    {%- else %}
    readback_done = decoded_req & ~decoded_req_is_wr;
    {%- endif %}
    {%- if ds.err_if_bad_addr or ds.err_if_bad_rw %}
    readback_err = decoded_err;
    {%- else %}
    readback_err = '0;
    {%- endif %}
end
