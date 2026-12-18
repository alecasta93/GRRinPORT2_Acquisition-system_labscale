"""Lettura Modbus RTU AI1: nessuna scrittura nella configurazione hardware."""
import fcntl
import os
import select
import struct
import termios
import time

PORT = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG03D42A-if00-port0"


class ModbusError(Exception):
    pass


def crc16(data):
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0xA001 if value & 1 else value >> 1
    return value


def decode_current(raw, low=0.0, high=100.0):
    current = raw / 1000.0
    if current < 3.6:
        state = "GUASTO_SENSORE_O_LOOP"
    elif current > 21.0:
        state = "GUASTO_SENSORE_O_LOOP"
    elif not 4.0 <= current <= 20.0:
        state = "FUORI_CAMPO_4_20_MA"
    else:
        state = "OK"
    temperature = low + (current - 4.0) * (high - low) / 16.0 if state == "OK" else None
    return {"current_ma": current, "temperature": temperature, "status": state}


class Thermocouple:
    def __init__(self, port=PORT, address=1, channel=0, timeout=0.8):
        self.port, self.address, self.channel = port, address, channel
        self.timeout = timeout
        self.fd = None
        self.mode = None

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.mode = None

    def connect(self):
        try:
            self.fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            # Impedisce due acquisizioni cooperative contemporanee sulla stessa porta.
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cfg = termios.tcgetattr(self.fd)
            cfg[0] = cfg[1] = cfg[3] = 0
            cfg[2] = termios.CS8 | termios.CLOCAL | termios.CREAD
            cfg[4] = cfg[5] = termios.B9600
            cfg[6][termios.VMIN] = cfg[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, cfg)
            self.mode = self.read_register(3, 0x1000 + self.channel)
        except Exception:
            self.close()
            raise

    def read_register(self, function, register):
        return self.read_registers(function, register, 1)[0]

    def read_registers(self, function, register, count):
        frame = struct.pack(">BBHH", self.address, function, register, count)
        frame += struct.pack("<H", crc16(frame))
        termios.tcflush(self.fd, termios.TCIFLUSH)
        time.sleep(0.005)  # Silenzio minimo tra due richieste a 9600 baud.
        offset = 0
        deadline = time.monotonic() + self.timeout
        while offset < len(frame):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [self.fd], [], remaining)[1]:
                raise ModbusError("Timeout invio RS485")
            offset += os.write(self.fd, frame[offset:])
        response = bytearray()
        expected = None
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                break
            chunk = os.read(self.fd, 256)
            if not chunk:
                raise ModbusError("Convertitore USB disconnesso")
            response.extend(chunk)
            if len(response) >= 3:
                expected = 5 if response[1] & 0x80 else 5 + response[2]
                if len(response) >= expected:
                    break
        if not response:
            raise ModbusError("Nessuna risposta dal Waveshare")
        if expected is None or len(response) != expected:
            raise ModbusError("Risposta Modbus incompleta o lunghezza non valida")
        if crc16(response[:-2]) != int.from_bytes(response[-2:], "little"):
            raise ModbusError("CRC Modbus non valido")
        if response[0] != self.address:
            raise ModbusError("Indirizzo Modbus inatteso")
        if response[1] == function | 0x80:
            raise ModbusError("Eccezione Modbus: %d" % response[2])
        if response[1] != function or response[2] != count * 2:
            raise ModbusError("Funzione o numero byte Modbus inattesi")
        return list(struct.unpack(">" + "H" * count, response[3:-2]))

    def sample(self):
        try:
            if self.fd is None:
                self.connect()
            if self.mode not in (2, 3):
                raise ModbusError("AI1 non configurato in corrente: modalita %s" % self.mode)
            result = decode_current(self.read_register(4, self.channel))
            result.update(mode=self.mode, error="")
            return result
        except Exception as exc:
            self.close()
            return {"current_ma": None, "temperature": None,
                    "status": "ERRORE_COMUNICAZIONE", "mode": None, "error": str(exc)}


# Indici Modbus a base zero: T1->AI1, T2->AI2, T3->AI5, T4->AI6.
INPUT_CHANNELS = (0, 1, 4, 5)
READ_COUNT = max(INPUT_CHANNELS) + 1


class ThermocoupleBank(Thermocouple):
    """Legge AI1, AI2, AI5, AI6; ignora i registri intermedi AI3 e AI4."""
    def __init__(self, port=PORT, address=1, timeout=0.8):
        super().__init__(port, address, timeout=timeout)
        self.modes = None

    def close(self):
        super().close()
        self.modes = None

    def sample_all(self):
        try:
            if self.fd is None:
                self.connect()
                self.modes = self.read_registers(3, 0x1000, READ_COUNT)
            values = self.read_registers(4, 0, READ_COUNT)
            result = {}
            for channel, input_index in enumerate(INPUT_CHANNELS, start=1):
                raw, mode = values[input_index], self.modes[input_index]
                if mode not in (2, 3):
                    sample = {"current_ma": None, "temperature": None,
                              "status": "MODALITA_NON_CORRENTE", "mode": mode,
                              "error": "AI%d: modalita %d, attesa 2 o 3" % (input_index + 1, mode)}
                else:
                    sample = decode_current(raw)
                    sample.update(mode=mode, error="")
                result["t%d" % channel] = sample
            return result
        except Exception as exc:
            self.close()
            return {"t%d" % channel: {"current_ma": None, "temperature": None,
                    "status": "ERRORE_COMUNICAZIONE", "mode": None, "error": str(exc)}
                    for channel in range(1, 5)}
