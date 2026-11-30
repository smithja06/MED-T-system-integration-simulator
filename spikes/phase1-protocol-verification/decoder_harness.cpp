// Phase 1 spike: compile the *unmodified* MED-T LED decoder sketch natively
// against mock Arduino headers and replay golden packets through it.
//
// Simulator-specific harness. The production sketch is #included by path at
// build time (MEDT_SKETCH); it is not copied into this repository.
//
// Build: g++ -std=c++14 -Imock_arduino -DMEDT_SKETCH="\"<path>\"" decoder_harness.cpp -o harness
// Run:   harness fixtures.txt
#include <Arduino.h>

namespace mock {
unsigned long now_ms = 0;
int pin_level[64] = {0};
}
MockSerial Serial;

#include MEDT_SKETCH  // defines setup(), loop(), receiveDepthData(), depthGrid, brightnessGrid

#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>

static std::vector<uint8_t> unhex(const std::string& h) {
  std::vector<uint8_t> out;
  for (size_t i = 0; i + 1 < h.size(); i += 2) out.push_back((uint8_t)std::stoul(h.substr(i, 2), nullptr, 16));
  return out;
}

int main(int argc, char** argv) {
  if (argc < 2) { std::fprintf(stderr, "usage: harness fixtures.txt\n"); return 2; }
  setup();
  std::ifstream in(argv[1]);
  std::string line;
  int failures = 0;
  while (std::getline(in, line)) {
    std::istringstream ss(line);
    std::string name, expect, hex;
    ss >> name >> expect >> hex;
    if (name.empty()) continue;
    // Sentinel: depthGrid = -1 is a value no valid packet produces.
    // brightnessGrid stays in range (0) because loop() indexes blinkHalfPeriodMs with it.
    for (int i = 0; i < num_LED; i++) { depthGrid[i] = -1; brightnessGrid[i] = 0; }
    Serial.feed(unhex(hex));
    receiveDepthData();
    bool applied = depthGrid[0] != -1;
    bool ok = (expect == "accept") == applied;
    if (!ok) failures++;
    std::printf("%-28s expect=%-6s applied=%-3s %s  depth=[", name.c_str(), expect.c_str(),
                applied ? "yes" : "no", ok ? "PASS" : "FAIL");
    for (int i = 0; i < num_LED; i++) std::printf("%d%s", depthGrid[i], i + 1 < num_LED ? "," : "");
    std::printf("] blink=[");
    for (int i = 0; i < num_LED; i++) std::printf("%d%s", brightnessGrid[i], i + 1 < num_LED ? "," : "");
    std::printf("]\n");
  }
  // Exercise one multiplex pass to prove the render path also runs natively.
  mock::now_ms = 0;
  loop();
  std::printf("loop() executed natively; PCA ch8..11 = %u %u %u %u\n", pwm.pin[8], pwm.pin[9], pwm.pin[10], pwm.pin[11]);
  std::printf("%s (%d failures)\n", failures ? "FAILED" : "ALL PASS", failures);
  return failures ? 1 : 0;
}
