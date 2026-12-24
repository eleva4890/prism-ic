v {xschem version=3.4.5 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
T {Tiny Tapeout  /  Static DAC} -390 -330 0 0 0.8 0.8 {layer=4}
T {Electrical ports after the checked VGND ties} -390 -270 0 0 0.43 0.43 {layer=8}
C {dac4.sym} 0 0 0 0 {name=Xcore}
N -320 -90 -180 -90 {}
C {devices/ipin.sym} -320 -90 0 0 {name=p32 lab=ui_in[0]}
N -320 -30 -180 -30 {}
C {devices/ipin.sym} -320 -30 0 0 {name=p33 lab=ui_in[1]}
N -320 30 -180 30 {}
C {devices/ipin.sym} -320 30 0 0 {name=p34 lab=ui_in[2]}
N -320 90 -180 90 {}
C {devices/ipin.sym} -320 90 0 0 {name=p35 lab=ui_in[3]}
N 180 0 320 0 {}
C {devices/iopin.sym} 320 0 0 0 {name=p36 lab=ua[0]}
N 0 -210 0 -150 {}
C {devices/iopin.sym} 0 -210 0 0 {name=p37 lab=VDPWR}
N 0 150 0 210 {}
C {devices/iopin.sym} 0 210 0 0 {name=p38 lab=VGND}
T {24 digital outputs tied to VGND on the mask} -390 265 0 0 0.4 0.4 {layer=4}
T {uo_out[7:0]    uio_out[7:0]    uio_oe[7:0]} -390 305 0 0 0.38 0.38 {layer=8}
T {Unused terminals} 580 -270 0 0 0.45 0.45 {layer=8}
C {devices/ipin.sym} 680 -200 0 0 {name=p39 lab=clk}
N 680 -200 750 -200 {}
C {devices/noconn.sym} 750 -200 0 0 {name=nc0}
C {devices/ipin.sym} 680 -150 0 0 {name=p40 lab=ena}
N 680 -150 750 -150 {}
C {devices/noconn.sym} 750 -150 0 0 {name=nc1}
C {devices/ipin.sym} 680 -100 0 0 {name=p41 lab=rst_n}
N 680 -100 750 -100 {}
C {devices/noconn.sym} 750 -100 0 0 {name=nc2}
C {devices/ipin.sym} 680 -50 0 0 {name=p42 lab=ui_in[4]}
N 680 -50 750 -50 {}
C {devices/noconn.sym} 750 -50 0 0 {name=nc3}
C {devices/ipin.sym} 680 0 0 0 {name=p43 lab=ui_in[5]}
N 680 0 750 0 {}
C {devices/noconn.sym} 750 0 0 0 {name=nc4}
C {devices/ipin.sym} 680 50 0 0 {name=p44 lab=ui_in[6]}
N 680 50 750 50 {}
C {devices/noconn.sym} 750 50 0 0 {name=nc5}
C {devices/ipin.sym} 680 100 0 0 {name=p45 lab=ui_in[7]}
N 680 100 750 100 {}
C {devices/noconn.sym} 750 100 0 0 {name=nc6}
C {devices/ipin.sym} 680 150 0 0 {name=p46 lab=uio_in[0]}
N 680 150 750 150 {}
C {devices/noconn.sym} 750 150 0 0 {name=nc7}
C {devices/ipin.sym} 680 200 0 0 {name=p47 lab=uio_in[1]}
N 680 200 750 200 {}
C {devices/noconn.sym} 750 200 0 0 {name=nc8}
C {devices/ipin.sym} 680 250 0 0 {name=p48 lab=uio_in[2]}
N 680 250 750 250 {}
C {devices/noconn.sym} 750 250 0 0 {name=nc9}
C {devices/ipin.sym} 680 300 0 0 {name=p49 lab=uio_in[3]}
N 680 300 750 300 {}
C {devices/noconn.sym} 750 300 0 0 {name=nc10}
C {devices/ipin.sym} 980 -200 0 0 {name=p50 lab=uio_in[4]}
N 980 -200 1050 -200 {}
C {devices/noconn.sym} 1050 -200 0 0 {name=nc11}
C {devices/ipin.sym} 980 -150 0 0 {name=p51 lab=uio_in[5]}
N 980 -150 1050 -150 {}
C {devices/noconn.sym} 1050 -150 0 0 {name=nc12}
C {devices/ipin.sym} 980 -100 0 0 {name=p52 lab=uio_in[6]}
N 980 -100 1050 -100 {}
C {devices/noconn.sym} 1050 -100 0 0 {name=nc13}
C {devices/ipin.sym} 980 -50 0 0 {name=p53 lab=uio_in[7]}
N 980 -50 1050 -50 {}
C {devices/noconn.sym} 1050 -50 0 0 {name=nc14}
C {devices/iopin.sym} 980 0 0 1 {name=p54 lab=ua[1]}
N 980 0 1050 0 {}
C {devices/noconn.sym} 1050 0 0 0 {name=nc15}
C {devices/iopin.sym} 980 50 0 1 {name=p55 lab=ua[2]}
N 980 50 1050 50 {}
C {devices/noconn.sym} 1050 50 0 0 {name=nc16}
C {devices/iopin.sym} 980 100 0 1 {name=p56 lab=ua[3]}
N 980 100 1050 100 {}
C {devices/noconn.sym} 1050 100 0 0 {name=nc17}
C {devices/iopin.sym} 980 150 0 1 {name=p57 lab=ua[4]}
N 980 150 1050 150 {}
C {devices/noconn.sym} 1050 150 0 0 {name=nc18}
C {devices/iopin.sym} 980 200 0 1 {name=p58 lab=ua[5]}
N 980 200 1050 200 {}
C {devices/noconn.sym} 1050 200 0 0 {name=nc19}
C {devices/iopin.sym} 980 250 0 1 {name=p59 lab=ua[6]}
N 980 250 1050 250 {}
C {devices/noconn.sym} 1050 250 0 0 {name=nc20}
C {devices/iopin.sym} 980 300 0 1 {name=p60 lab=ua[7]}
N 980 300 1050 300 {}
C {devices/noconn.sym} 1050 300 0 0 {name=nc21}
