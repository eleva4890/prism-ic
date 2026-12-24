`timescale 1ns/1ps
module tb;
    reg clk=0, rst_n=0, ena=0, sample=0, bs=0, scl=1, release_sda=1, test_bs=0;
    reg [1:0] addr;
    wire [7:0] oe, out, debug;
    wire sda = release_sda && !oe[0];
    sensor dut(clk,rst_n,ena,sample,bs,scl,sda,test_bs,addr,oe,out,debug);
    always #125 clk = ~clk;
    always @(negedge clk) if (out !== 0 || oe[7:1] !== 0 || (!ena && (oe !== 0 || debug !== 0)))
        $fatal(1,"non-open-drain or disabled output");
    integer half, i, k, j;
    reg stream[0:12287];
    reg [15:0] data;
    reg [7:0] request;
    task pulse(input bit released);
        begin release_sda=released; # (half); scl=1; # (half); scl=0; end
    endtask
    initial begin
        $readmemb("bits.txt",stream);
        repeat(8) @(negedge clk);
        rst_n=1;
        for (j=0;j<3;j=j+1) begin
            ena=1; addr=j; half=(j==0 ? 5000 : 1250);
            test_bs=(j==1);
            for (i=0;i<4096;i=i+1) begin
                bs=stream[4096*j+i]; sample=1;
                @(negedge clk);
                if (debug !== {5'b0,test_bs,test_bs && bs,i==4095}) $fatal(1,"debug or ready");
                sample=0; repeat(7) @(negedge clk);
            end
            request={5'b10010,addr,1'b1};
            release_sda=0; #(half); scl=0;
            for(k=7;k>=0;k=k-1) pulse(request[k]);
            pulse(1); if (sda !== 0) $fatal(1,"address not acknowledged");
            for(k=15;k>=0;k=k-1) begin
                pulse(1); data[k]=sda;
                if (k==8) pulse(0);
            end
            pulse(1); if (sda !== 1) $fatal(1,"SDA not released");
            release_sda=0; #(half); scl=1; #(half); release_sda=1; #(half);
            $display("READ %0d %0d",j,data);
            #1; ena=0; repeat(8) @(negedge clk);
        end
        $finish;
    end
endmodule
