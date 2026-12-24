`timescale 1ns/1ps
module tb_qualifier;
  reg clk = 0, reset_n = 0;
  reg [9:0] sample_mv = 0;
  reg [9:0] samples [0:9];
  wire above, ready;
  integer i;
  qualifier dut(clk, reset_n, sample_mv, above, ready);
  initial begin
    $readmemh("samples.hex", samples);
    #1 clk = 1; #1 clk = 0;
    if (ready !== 0) $fatal(1, "bad reset");
    reset_n = 1;
    #247;
    for (i = 0; i < 10; i = i + 1) begin
      sample_mv = samples[i];
      #1 clk = 1; #1 clk = 0;
      $display("sample %0d %0d %b %b", i, sample_mv, above, ready);
      #498;
    end
  end
endmodule
