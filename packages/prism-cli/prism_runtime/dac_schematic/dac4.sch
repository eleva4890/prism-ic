v {xschem version=3.4.5 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
T {4-bit R-2R ladder} -380 -250 0 0 0.8 0.8 {layer=4}
T {SKY130A  /  13 high-poly units  /  1.41 x 40 um} -380 -195 0 0 0.4 0.4 {layer=8}
N -340 0 -340 40 {}
C {sky130_fd_pr/res_high_po_1p41.sym} -340 70 0 0 {name=RT1 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N -410 70 -360 70 {}
C {devices/lab_pin.sym} -410 70 0 0 {name=p5 lab=VSS}
N -340 100 -340 160 {}
C {sky130_fd_pr/res_high_po_1p41.sym} -340 190 0 0 {name=RT2 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N -410 190 -360 190 {}
C {devices/lab_pin.sym} -410 190 0 0 {name=p6 lab=VSS}
N -340 220 -340 280 {}
C {devices/iopin.sym} -340 280 0 0 {name=p7 lab=VSS}
N 0 0 0 40 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 0 70 0 0 {name=RB0 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N -70 70 -20 70 {}
C {devices/lab_pin.sym} -70 70 0 0 {name=p8 lab=VSS}
N 0 100 0 160 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 0 190 0 0 {name=RA0 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N -70 190 -20 190 {}
C {devices/lab_pin.sym} -70 190 0 0 {name=p9 lab=VSS}
N 0 220 0 290 {}
C {drv.sym} 0 370 0 0 {name=Xbit0}
N 0 450 0 520 {}
C {devices/ipin.sym} 0 520 1 0 {name=p10 lab=D0}
C {devices/iopin.sym} -110 370 0 1 {name=p11 lab=VDD}
C {devices/lab_pin.sym} 110 370 0 1 {name=p12 lab=VSS}
N -340 0 0 0 {}
N 340 0 340 40 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 340 70 0 0 {name=RB1 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 270 70 320 70 {}
C {devices/lab_pin.sym} 270 70 0 0 {name=p13 lab=VSS}
N 340 100 340 160 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 340 190 0 0 {name=RA1 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 270 190 320 190 {}
C {devices/lab_pin.sym} 270 190 0 0 {name=p14 lab=VSS}
N 340 220 340 290 {}
C {drv.sym} 340 370 0 0 {name=Xbit1}
N 340 450 340 520 {}
C {devices/ipin.sym} 340 520 1 0 {name=p15 lab=D1}
C {devices/lab_pin.sym} 230 370 0 0 {name=p16 lab=VDD}
C {devices/lab_pin.sym} 450 370 0 1 {name=p17 lab=VSS}
N 0 0 140 0 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 170 0 1 0 {name=RS1 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 170 -60 170 -20 {}
C {devices/lab_pin.sym} 170 -60 0 0 {name=p18 lab=VSS}
N 200 0 340 0 {}
N 680 0 680 40 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 680 70 0 0 {name=RB2 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 610 70 660 70 {}
C {devices/lab_pin.sym} 610 70 0 0 {name=p19 lab=VSS}
N 680 100 680 160 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 680 190 0 0 {name=RA2 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 610 190 660 190 {}
C {devices/lab_pin.sym} 610 190 0 0 {name=p20 lab=VSS}
N 680 220 680 290 {}
C {drv.sym} 680 370 0 0 {name=Xbit2}
N 680 450 680 520 {}
C {devices/ipin.sym} 680 520 1 0 {name=p21 lab=D2}
C {devices/lab_pin.sym} 570 370 0 0 {name=p22 lab=VDD}
C {devices/lab_pin.sym} 790 370 0 1 {name=p23 lab=VSS}
N 340 0 480 0 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 510 0 1 0 {name=RS2 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 510 -60 510 -20 {}
C {devices/lab_pin.sym} 510 -60 0 0 {name=p24 lab=VSS}
N 540 0 680 0 {}
N 1020 0 1020 40 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 1020 70 0 0 {name=RB3 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 950 70 1000 70 {}
C {devices/lab_pin.sym} 950 70 0 0 {name=p25 lab=VSS}
N 1020 100 1020 160 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 1020 190 0 0 {name=RA3 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 950 190 1000 190 {}
C {devices/lab_pin.sym} 950 190 0 0 {name=p26 lab=VSS}
N 1020 220 1020 290 {}
C {drv.sym} 1020 370 0 0 {name=Xbit3}
N 1020 450 1020 520 {}
C {devices/ipin.sym} 1020 520 1 0 {name=p27 lab=D3}
C {devices/lab_pin.sym} 910 370 0 0 {name=p28 lab=VDD}
C {devices/lab_pin.sym} 1130 370 0 1 {name=p29 lab=VSS}
N 680 0 820 0 {}
C {sky130_fd_pr/res_high_po_1p41.sym} 850 0 1 0 {name=RS3 L=40 mult=1 model=res_high_po_1p41 spiceprefix=X}
N 850 -60 850 -20 {}
C {devices/lab_pin.sym} 850 -60 0 0 {name=p30 lab=VSS}
N 880 0 1020 0 {}
N 1020 0 1260 0 {}
C {devices/opin.sym} 1260 0 0 0 {name=p31 lab=UA0}
T {2R termination} -375 312 0 0 0.38 0.38 {layer=8}
T {LSB} -34 560 0 0 0.4 0.4 {layer=8}
T {MSB} 994 560 0 0 0.4 0.4 {layer=8}
