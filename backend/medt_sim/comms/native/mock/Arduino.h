// SIMULATOR-SPECIFIC mock of the Arduino core surface used by the MED-T LED firmware.
// NOT production code. Provides a virtual microsecond clock, a time-stamped UART RX queue and a trace hook.
//
// Time model (FW-01): one global virtual clock in microseconds.
//   millis()  = now_us / 1000          micros() = now_us
//   delayMicroseconds(n) advances now_us by n      delay(ms) advances now_us by ms*1000
// Nothing else advances time (the host advances it explicitly between loop() calls if a loop is idle).
#pragma once
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <deque>
#include <utility>

#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define INPUT 0

template <typename T, typename L, typename H>
T constrain(T x, L lo, H hi) { return x < lo ? (T)lo : (x > hi ? (T)hi : x); }

namespace mock {
extern uint64_t now_us;
extern int pin_level[64];
// trace hook implemented by the host: kind 'g' = GPIO write, 'p' = PCA9685 pin write, 'f' = PWM frequency
void on_event(char kind, int channel, int value);
}

inline unsigned long millis() { return (unsigned long)(mock::now_us / 1000ULL); }
inline unsigned long micros() { return (unsigned long)mock::now_us; }
inline void delayMicroseconds(unsigned int us) { mock::now_us += us; }
inline void delay(unsigned long ms) { mock::now_us += (uint64_t)ms * 1000ULL; }
inline void pinMode(int, int) {}
inline void digitalWrite(int pin, int v) {
  mock::on_event('g', pin, v);  // host integrates output up to now BEFORE the level changes
  if (pin >= 0 && pin < 64) mock::pin_level[pin] = v;
}

// UART RX with per-byte arrival times: a byte is readable only once now_us >= its arrival time.
class MockSerial {
 public:
  std::deque<std::pair<uint64_t, uint8_t>> rx;
  void begin(unsigned long) {}
  void setTimeout(unsigned long) {}
  int available() {
    int n = 0;
    for (auto& b : rx) {
      if (b.first > mock::now_us) break;
      ++n;
    }
    return n;
  }
  int read() {
    if (rx.empty() || rx.front().first > mock::now_us) return -1;
    int v = rx.front().second;
    rx.pop_front();
    return v;
  }
  template <typename T> void print(const T&) {}
  template <typename T> void println(const T&) {}
  void println() {}
};
extern MockSerial Serial;
