v {xschem version=3.4.5 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
N -100 0 -30 0 {}
N 30 0 100 0 {}
N 100 0 100 30 {}
N 100 90 100 120 {}
C {devices/ipin.sym} -100 0 0 0 {name=p1 lab=IN}
C {devices/opin.sym} 100 0 0 0 {name=p2 lab=OUT}
C {devices/iopin.sym} 100 120 0 0 {name=p3 lab=VSS}
C {devices/res.sym} 0 0 1 0 {name=R1 value=1k}
C {devices/capa.sym} 100 60 0 0 {name=C1 value=1n}
