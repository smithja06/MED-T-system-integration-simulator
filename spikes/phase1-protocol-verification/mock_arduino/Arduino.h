// Simulator-specific mock of the Arduino core surface used by the MED-T
// LED firmware sketches. NOT production code. Phase 1 feasibility spike only.
#pragma once
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <deque>
#include <vector>
#define HIGH 1
#define LOW 0
#define OUTPUT 1
template <typename T, typename L, typename H>
T constrain(T x, L lo, H hi) { return x < lo ? (T)lo : (x > hi ? (T)hi : x); }
namespace mock {
extern unsigned long now_ms;
extern int pin_level[64];
}
inline unsigned long millis() { return mock::now_ms; }
inline void delayMicroseconds(unsigned int) {}
inline void delay(unsigned long ms) { mock::now_ms += ms; }
inline void pinMode(int, int) {}
inline void digitalWrite(int pin, int v) { mock::pin_level[pin] = v; }
class MockSerial {
 public:
  std::deque<uint8_t> rx;
  void begin(unsigned long) {}
  void setTimeout(unsigned long) {}
  int available() { return (int)rx.size(); }
  int read() { if (rx.empty()) return -1; int b = rx.front(); rx.pop_front(); return b; }
  void feed(const std::vector<uint8_t>& bytes) { rx.insert(rx.end(), bytes.begin(), bytes.end()); }
};
extern MockSerial Serial;
