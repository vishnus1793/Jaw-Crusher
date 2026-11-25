import time
from pymodbus.client import ModbusSerialClient as C
c = C(port="COM4", baudrate=9600, parity="E", stopbits=1, bytesize=8, timeout=0.4)
print("open:", c.connect())
t0 = time.time(); ok = 0; n = 0
while time.time() - t0 < 30:
    r = c.read_holding_registers(3, 2, slave=1); n += 1
    if not r.isError():
        ok += 1; print("REPLY", r.registers)
    time.sleep(0.1)
c.close(); print("sent", n, "replies", ok)