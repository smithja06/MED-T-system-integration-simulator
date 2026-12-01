// SIMULATOR-SPECIFIC mock (no I2C bus timing is modelled).
#pragma once
struct MockWire {
  void begin() {}
};
static MockWire Wire;
