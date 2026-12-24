v {xschem version=3.4.5 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
T {Non-inverting bit driver} -190 -390 0 0 0.75 0.75 {layer=4}
T {Input stage                                    Ladder drive} -190 -335 0 0 0.40 0.40 {layer=8}
C {sky130_fd_pr/pfet_01v8.sym} 0 -120 0 0 {name=Mp0 model=pfet_01v8 spiceprefix=X L=0.15 W=2 nf=1 mult=1 ad=0.58 as=0.58 pd=4.58 ps=4.58 nrd=0.145 nrs=0.145 sa=0 sb=0 sd=0}
N 20 -230 20 -150 {}
N 20 -120 60 -120 {}
N 60 -180 60 -120 {}
N 20 -180 60 -180 {}
N 20 -90 20 0 {}
N -70 -120 -20 -120 {}
N -70 -120 -70 0 {}
C {sky130_fd_pr/nfet_01v8.sym} 0 120 0 0 {name=Mn0 model=nfet_01v8 spiceprefix=X L=0.15 W=1 nf=1 mult=1 ad=0.29 as=0.29 pd=2.58 ps=2.58 nrd=0.29 nrs=0.29 sa=0 sb=0 sd=0}
N 20 150 20 230 {}
N 20 120 60 120 {}
N 60 120 60 180 {}
N 20 180 60 180 {}
N 20 0 20 90 {}
N -70 120 -20 120 {}
N -70 0 -70 120 {}
C {sky130_fd_pr/pfet_01v8.sym} 420 -120 0 0 {name=Mp1 model=pfet_01v8 spiceprefix=X L=0.15 W=8 nf=1 mult=1 ad=2.32 as=2.32 pd=16.58 ps=16.58 nrd=0.03625 nrs=0.03625 sa=0 sb=0 sd=0}
N 440 -230 440 -150 {}
N 440 -120 480 -120 {}
N 480 -180 480 -120 {}
N 440 -180 480 -180 {}
N 440 -90 440 0 {}
N 350 -120 400 -120 {}
N 350 -120 350 0 {}
C {sky130_fd_pr/nfet_01v8.sym} 420 120 0 0 {name=Mn1 model=nfet_01v8 spiceprefix=X L=0.15 W=4 nf=1 mult=1 ad=1.16 as=1.16 pd=8.58 ps=8.58 nrd=0.0725 nrs=0.0725 sa=0 sb=0 sd=0}
N 440 150 440 230 {}
N 440 120 480 120 {}
N 480 120 480 180 {}
N 440 180 480 180 {}
N 440 0 440 90 {}
N 350 120 400 120 {}
N 350 0 350 120 {}
N -190 0 -70 0 {}
C {devices/ipin.sym} -190 0 0 0 {name=p1 lab=D}
N 20 0 350 0 {}
N 440 0 650 0 {}
C {devices/opin.sym} 650 0 0 0 {name=p2 lab=Y}
N -190 -230 20 -230 {}
N 20 -230 440 -230 {}
C {devices/iopin.sym} -190 -230 0 0 {name=p3 lab=VDD}
N -190 230 20 230 {}
N 20 230 440 230 {}
C {devices/iopin.sym} -190 230 0 0 {name=p4 lab=VSS}
