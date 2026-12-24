## How it works

Four non-inverting CMOS buffers drive a static R-2R ladder. The ideal voltage at UA0 is the local 1.8 V supply times the unsigned code divided by 16. No clock, reset or calibration is required. The output is unbuffered; changing several bits can cause short glitches.

## How to test

Select the powered design and connect a high-impedance voltmeter between the analog pin assigned to UA0 and ground. Keep unused inputs low. Set UI3..UI0 to 0000, 1000 and 1111. Wait at least 1 ms after each change. Expect approximately 0, 0.9 and 1.69 V. Step through all sixteen codes and check that voltage increases at each step.

## External hardware

A voltmeter or high-impedance probe (at least 1 megohm, up to 50 pF). Do not drive the output, connect an LED or use 50 ohm termination.
