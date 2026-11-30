// Mock PCA9685 driver: records the last value written to each channel.
#pragma once
#include <cstdint>
class Adafruit_PWMServoDriver {
 public:
  explicit Adafruit_PWMServoDriver(uint8_t) {}
  void begin() {}
  void setPWMFreq(float) {}
  void setPin(uint8_t ch, uint16_t v) { pin[ch] = v; }
  void setPWM(uint8_t ch, uint16_t, uint16_t off) { pin[ch] = off; }
  uint16_t pin[16] = {0};
};
