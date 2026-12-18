from machine import Pin, PWM, ADC, I2C
import time
import math

# ==============================================================================
# 1. EMBEDDED DRIVERS (LCD1602 & 4x4 KEYPAD)
# ==============================================================================

class I2cLcd:
    def __init__(self, i2c, addr=0x27):
        self.i2c = i2c
        self.addr = addr
        self.backlight = 0x08
        time.sleep_ms(20)
        self._write_init()

    def _write_nibble(self, nibble, mode=0):
        byte = (nibble & 0xF0) | mode | self.backlight
        try:
            self.i2c.writeto(self.addr, bytes([byte | 0x04]))
            self.i2c.writeto(self.addr, bytes([byte & ~0x04]))
        except Exception:
            pass

    def _write_cmd(self, cmd):
        self._write_nibble(cmd & 0xF0, 0)
        self._write_nibble((cmd << 4) & 0xF0, 0)
        time.sleep_ms(2)

    def _write_data(self, data):
        self._write_nibble(data & 0xF0, 1)
        self._write_nibble((data << 4) & 0xF0, 1)

    def _write_init(self):
        for _ in range(3):
            self._write_nibble(0x30, 0)
            time.sleep_ms(5)
        self._write_nibble(0x20, 0)
        time.sleep_ms(2)
        self._write_cmd(0x28)  # 2 lines, 5x8 font
        self._write_cmd(0x0C)  # Display ON, Cursor OFF
        self._write_cmd(0x01)  # Clear
        time.sleep_ms(2)
        self._write_cmd(0x06)

    def move_to(self, col, line):
        addr = col + (0x40 if line == 1 else 0)
        self._write_cmd(0x80 | addr)

    def putstr(self, string):
        for char in string:
            self._write_data(ord(char))


class Keypad4x4:
    def __init__(self, row_pins, col_pins):
        self.row_pins = [Pin(p, Pin.OUT) for p in row_pins]
        for p in self.row_pins:
            p.value(1)
        self.col_pins = [Pin(p, Pin.IN, Pin.PULL_UP) for p in col_pins]
        self.keys = [
            ['1', '2', '3', 'A'],
            ['4', '5', '6', 'B'],
            ['7', '8', '9', 'C'],
            ['*', '0', '#', 'D']
        ]
        self.last_key = None
        self.last_time = 0

    def get_key(self):
        now = time.ticks_ms()
        if time.ticks_diff(now, self.last_time) < 180:
            return None
            
        pressed = None
        for r_idx, r_pin in enumerate(self.row_pins):
            r_pin.value(0)
            for c_idx, c_pin in enumerate(self.col_pins):
                if c_pin.value() == 0:
                    pressed = self.keys[r_idx][c_idx]
                    break
            r_pin.value(1)
            if pressed:
                break
                
        if pressed != self.last_key:
            self.last_key = pressed
            if pressed:
                self.last_time = now
                return pressed
        return None

# ==============================================================================
# 2. HARDWARE INITIALIZATION
# ==============================================================================

# I2C Display (GP0 SDA, GP1 SCL)
i2c = I2C(0, sda=Pin(0), scl=Pin(1), freq=400000)
lcd = I2cLcd(i2c, addr=0x27)

# 4x4 Keypad (Rows GP2-GP5, Cols GP6-GP9)
keypad = Keypad4x4(row_pins=[2, 3, 4, 5], col_pins=[6, 7, 8, 9])

# NTC Thermistor connected to GP26 (ADC Pin 0)
temp_sensor = ADC(26)

# Servo Motor on GP15 (50 Hz PWM)
servo = PWM(Pin(15))
servo.freq(50)

# Limit Switches with internal pull-up resistors (0 = Pressed)
limit_open = Pin(14, Pin.IN, Pin.PULL_UP)   # Top limit (Vent Open)
limit_closed = Pin(13, Pin.IN, Pin.PULL_UP) # Bottom limit (Vent Closed)

# RGB LED PWM Channels (GP10=Red, GP11=Green, GP12=Blue)
rgb_r = PWM(Pin(10))
rgb_g = PWM(Pin(11))
rgb_b = PWM(Pin(12))
for pwm in (rgb_r, rgb_g, rgb_b):
    pwm.freq(1000)

# ==============================================================================
# 3. NTC THERMISTOR CONVERSION & HYSTERESIS
# ==============================================================================

# Default Hot Setpoint: 35.0 °C (Vent closes 2.0 °C lower at 33.0 °C)
target_setpoint_c = 35.0

def read_temperature_celsius():
    """
    Reads NTC Thermistor analog voltage via Pico ADC (GP26)
    and converts it to exact °C using the Beta parameter formula.
    """
    raw_adc = temp_sensor.read_u16()
    
    # Guard against 0 or 65535 bound division-by-zero
    if raw_adc < 1:
        raw_adc = 1
    elif raw_adc > 65534:
        raw_adc = 65534
        
    # Calculate thermistor resistance R_ntc (10k module)
    r_ntc = 10000.0 * (raw_adc / (65535.0 - raw_adc))
    
    # Standard Beta formula parameters for 10k NTC (Beta = 3950, T0 = 25 °C = 298.15 K)
    beta = 3950.0
    t0 = 298.15
    r0 = 10000.0
    
    steinhart = (math.log(r_ntc / r0) / beta) + (1.0 / t0)
    temp_k = 1.0 / steinhart
    temp_c = temp_k - 273.15
    return temp_c

def set_servo_angle(angle_degrees):
    """Maps 0-180 degrees to 1.0 ms to 2.0 ms PWM pulse widths."""
    pulse_ns = 1000000 + (angle_degrees * 1000000 // 180)
    servo.duty_ns(pulse_ns)

def update_rgb_heatmap(temp_c):
    """
    Maps real temperature (15°C to 45°C) to an RGB thermal color gradient:
    15°C = Cyan/Blue | 30°C = Green | 45°C = Red
    """
    ratio = min(max((temp_c - 15.0) / 30.0, 0.0), 1.0)
    
    if ratio < 0.5:
        sub = ratio * 2.0
        red, green, blue = 0, int(sub * 255), int((1.0 - sub) * 255)
    else:
        sub = (ratio - 0.5) * 2.0
        red, green, blue = int(sub * 255), int((1.0 - sub) * 255), 0
    
    rgb_r.duty_u16(max(0, min(65535, red * 257)))
    rgb_g.duty_u16(max(0, min(65535, green * 257)))
    rgb_b.duty_u16(max(0, min(65535, blue * 257)))

# System Startup Position
set_servo_angle(0)
vent_is_open = False
input_buffer = ""
last_lcd_update = 0

print("🌿 Smart Greenhouse NTC Thermistor Control System Operational")

# ==============================================================================
# 4. MAIN CONTROL LOOP
# ==============================================================================

while True:
    # 1. Read Real Temperature from NTC Thermistor
    temp_c = read_temperature_celsius()
    
    # 2. Process Keypad Setpoint Inputs
    key = keypad.get_key()
    if key:
        if key in '0123456789':
            if len(input_buffer) < 2:
                input_buffer += key
        elif key == '*':
            input_buffer = ""  # Clear entry
        elif key == '#':
            if len(input_buffer) > 0:
                val = float(input_buffer)
                if -20 <= val <= 65.0:
                    target_setpoint_c = val
                    print(f"🎯 NEW TARGET SETPOINT: {target_setpoint_c:.1f}°C")
                input_buffer = ""
        elif key == 'A':
            target_setpoint_c = 40.0  # Quick Preset 30°C
            input_buffer = ""
        elif key == 'B':
            target_setpoint_c = 35.0  # Quick Preset 35C
            input_buffer = ""
        elif key == "C":
            target_setpoint_c = 30.0 # Quick Preset 30C 

    # 3. Evaluate Limit Switches & Hysteresis State Machine
    at_open_limit = (limit_open.value() == 0)
    at_closed_limit = (limit_closed.value() == 0)
    
    open_threshold = target_setpoint_c
    close_threshold = target_setpoint_c - 2.0  # 2.0 °C Hysteresis deadband
    
    if temp_c > open_threshold:
        target_open = True
    elif temp_c < close_threshold:
        target_open = False
    else:
        target_open = vent_is_open  # Hold current state inside deadband

    # 4. Actuate Servo Motor with Interlocks
    if target_open and not vent_is_open:
        if not at_open_limit:
            vent_is_open = True
            set_servo_angle(180)
            print(f"🔥 HOT ({temp_c:.1f}°C > {open_threshold:.1f}°C): Opening Vent")
            
    elif not target_open and vent_is_open:
        if not at_closed_limit:
            vent_is_open = False
            set_servo_angle(0)
            print(f"❄️ COOL ({temp_c:.1f}°C < {close_threshold:.1f}°C): Closing Vent")

    # 5. Update Continuous Visual Heat Map
    update_rgb_heatmap(temp_c)
    
    # 6. Refresh LCD Display Every 200 ms
    now = time.ticks_ms()
    if time.ticks_diff(now, last_lcd_update) > 200:
        last_lcd_update = now
        
        line1_str = f"T:{temp_c:4.1f}C Set:{target_setpoint_c:2.0f}C"
        
        if len(input_buffer) > 0:
            line2_str = f"Enter: {input_buffer}_ (#=OK)"
        elif at_open_limit:
            line2_str = "Vent: TOP LIMIT!"
        elif at_closed_limit:
            line2_str = "Vent: BOT LIMIT!"
        else:
            line2_str = f"Vent: {'OPEN  (180)' if vent_is_open else 'CLOSED (0) '}"
            
        lcd.move_to(0, 0)
        lcd.putstr(line1_str[:16])
        lcd.move_to(0, 1)
        lcd.putstr(line2_str[:16])

    time.sleep(0.02)