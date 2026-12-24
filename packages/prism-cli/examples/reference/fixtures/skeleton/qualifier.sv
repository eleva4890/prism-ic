// L1 synchronous receiver: qualify two consecutive high samples, clear on a low sample.
module qualifier(input wire clk, reset_n, input wire [9:0] sample_mv,
                 output wire above, output reg ready);
  reg previous;
  assign above = sample_mv >= 10'd750;
  always @(posedge clk) begin
    if (!reset_n) begin
      previous <= 1'b0;
      ready <= 1'b0;
    end else begin
      previous <= above;
      ready <= previous && above;
    end
  end
endmodule
