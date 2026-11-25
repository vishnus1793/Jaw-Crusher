# from pymodbus.client import ModbusSerialClient as C
# for baud in (4800, 9600, 19200, 38400):
#     for par in ("N", "E", "O"):
#         for stop in (1, 2):
#             c = C(port="COM4", baudrate=baud, parity=par, stopbits=stop, bytesize=8, timeout=0.6)
#             if not c.connect():
#                 print("cannot open"); raise SystemExit
#             ok = False
#             for slave in (1, 2, 3):
#                 r = c.read_holding_registers(3, 2, slave=slave)
#                 if not r.isError():
#                     print("REPLY", baud, par, stop, "slave", slave, r.registers); ok = True
#             c.close()
#             if not ok:
#                 print("none  ", baud, par, stop)

import serial, time
s = serial.Serial("COM4", 9600, parity="E", stopbits=1, timeout=0.5)
s.write(b"\x55" * 8)
time.sleep(0.3)
print(s.read(32))