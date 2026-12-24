`default_nettype none
// Custom GDS interface only. The analog output is not a Verilog driver.
module tt_um_eleva4890_dac4 (
    input  wire       VGND, VDPWR,
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    inout  wire [7:0] ua,
    input  wire       ena, clk, rst_n
);
    assign uo_out = 8'b0;
    assign uio_out = 8'b0;
    assign uio_oe = 8'b0;
endmodule
`default_nettype wire
