// SIMULATOR-SPECIFIC mock of the PCA9685 driver used by the MED-T LED firmware.
// Records every write (time-stamped through mock::on_event) and the latest value per channel.
// Semantics follow the Adafruit library's setPin(): values are clamped to 0..4095; 0 = output fully low,
// >= 4095 = output fully high, otherwise duty = val/4095 high. (Electrical/LED behaviour is NOT modelled here.)
#pragma once
#include <cstdint>
#include "Arduino.h"

class Adafruit_PWMServoDriver {
 public:
  explicit Adafruit_PWMServoDriver(uint8_t addr = 0x40) : address(addr) {}
  void begin() {}
  void setPWMFreq(float f) { freq = f; mock::on_event('f', -1, (int)f); }
  void setPin(uint8_t ch, uint16_t val, bool invert = false) {
    uint16_t v = val > 4095 ? 4095 : val;
    if (invert) v = 4095 - v;
    mock::on_event('p', ch, v);  // integrate before the change
    if (ch < 16) pin[ch] = v;
  }
  uint8_t address;
  float freq = 0;
  uint16_t pin[16] = {0};
};
