// L1 signal path only: 4096 samples, triangular sinc^2 weights, Q0.16, TEMP_DATA read.
// The phase generator, acquisition enable and the ideal modulator belong to the TB.
module sensor(input clk, rst_n, ena, sample, bs, scl, sda, test_bs,
              input [1:0] addr, output [7:0] uio_oe, uio_out, uo_out);
    reg [11:0] count;
    reg [22:0] acc;
    reg [15:0] result;
    reg ready;
    // 1..2048,2047..0, sum = 2^22. Saturate a full-scale stream.
    wire [11:0] weight = count[11] ? 12'd4095-count : count+1'b1;
    wire [22:0] next_acc = acc + (bs ? {11'b0,weight} : 23'b0);
    always @(posedge clk) begin
        if (!rst_n || !ena) begin
            count <= 0; acc <= 0; ready <= 0; result <= 0;
        end else if (sample) begin
            count <= count+1'b1;
            ready <= &count;
            if (&count) begin
                result <= next_acc[22] ? 16'hffff : next_acc[21:6];
                acc <= 0;
            end else acc <= next_acc;
        end
    end
    assign uo_out = ena ? {5'b0,test_bs && sample,test_bs && bs,ready} : 8'b0;
    assign uio_out = 8'b0;
    reg [2:0] s, d;
    reg [5:0] phase;
    reg [7:0] request;
    reg [15:0] tx;
    reg drive, nack;
    assign uio_oe = {7'b0,ena && rst_n && drive};
    always @(posedge clk) begin
        s <= {s[1:0],scl}; d <= {d[1:0],sda};
        if (!rst_n || !ena) begin
            phase <= 0; drive <= 0; request <= 0; tx <= 0;
        end else if (s[2:1] == 3 && d[2] != d[1]) begin
            phase <= d[1] ? 0 : 1; // STOP / START
            drive <= 0;
        end else if (phase != 0) begin
            if (s[2:1] == 1 && phase <= 9) request <= {request[6:0],d[1]};
            if (s[2:1] == 1 && phase == 19) nack <= d[1];
            if (s[2:1] == 2) begin
                phase <= phase + 1'b1;
                if (phase == 9) begin
                    if (request == {5'b10010,addr,1'b1}) begin
                        drive <= 1; tx <= result;
                    end else phase <= 0;
                end else if (phase == 18 || phase == 27) drive <= 0;
                else if (phase == 28 || (phase == 19 && nack)) begin
                    phase <= 0; drive <= 0;
                end else if (phase >= 10) begin
                    drive <= !tx[15]; tx <= {tx[14:0],1'b0};
                end
            end
        end
    end
endmodule
