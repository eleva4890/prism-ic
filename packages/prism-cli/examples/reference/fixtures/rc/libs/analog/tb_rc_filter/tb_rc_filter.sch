v {xschem version=3.4.5 file_version=1.2}
G {}
K {}
V {}
S {}
E {}
N -140 0 -40 0 {}
N 40 0 100 0 {}
C {analog/rc_filter/rc_filter.sym} 0 0 0 0 {name=X1}
C {analog/step/step.sym} -140 30 0 0 {name=Vin value="PULSE(0 1 10n 1n 1n 10u 20u)"}
C {devices/gnd.sym} -140 60 0 0 {name=l1 lab=GND}
C {devices/gnd.sym} 0 40 0 0 {name=l2 lab=GND}
C {devices/lab_pin.sym} -80 0 0 0 {name=l3 lab=IN}
C {devices/lab_pin.sym} 100 0 0 0 {name=l4 lab=OUT}
C {devices/code_shown.sym} -140 140 0 0 {name=commands only_toplevel=true value=".tran 20n 5u
.meas tran out_final FIND v(OUT) AT=4.9u
.meas tran out_peak MAX v(OUT)"}
