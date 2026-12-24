v {xschem version=3.4.5 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
N -180 20 -40 20 {}
N -40 -30 -40 -20 {}
N -40 -30 0 -30 {}
N 0 -30 100 -30 {}
N -180 80 -180 100 {}
N 0 30 0 100 {}
N 100 30 100 100 {}
N -180 100 0 100 {}
N 0 100 100 100 {}
C {analog/step/step.sym} -180 50 0 0 {name=Vin value="PULSE(0 1 10n 1n 1n 2.5u 10u)"}
C {devices/vccs.sym} 0 0 0 0 {name=G1 value=1m}
C {devices/capa.sym} 100 0 0 0 {name=C1 value=1n}
C {devices/gnd.sym} 0 100 0 0 {name=l1 lab=GND}
C {devices/lab_pin.sym} -120 20 0 0 {name=l2 lab=IN}
C {devices/lab_pin.sym} 100 -30 0 0 {name=l3 lab=OUT}
C {devices/code_shown.sym} -180 180 0 0 {name=commands only_toplevel=true value="__ANALYSIS__"}
