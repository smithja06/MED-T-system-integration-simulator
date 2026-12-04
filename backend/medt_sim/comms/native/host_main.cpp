// MED-T native firmware host (SIMULATOR-SPECIFIC). Executes the UNMODIFIED production LED sketch
// (vendored/ESP32_CodeForHeatmap.cpp, hash-pinned) against the mock HAL in mock/.
//
// Host IPC (NOT the MED-T UART wire protocol): one request line on stdin, one JSON reply line on stdout.
//   RX <t0_us> <byte_us> <hex>   queue UART bytes; byte i becomes readable at t0_us + (i+1)*byte_us
//   RXV <hex> <t_1> ... <t_n>    queue n UART bytes with explicit integer arrival times (non-decreasing, >= last
//                                queued); used by the comms runtime, which computes exact arrivals (Phase 3.1)
//   RUN <until_us>               call loop() until the virtual clock reaches until_us; report state + output
//   STATE                        report state without running
//   QUIT                         exit
// Every reply carries "ok". Errors never crash the host; malformed requests return ok=false.
// Request correlation (Phase 3.6, internal IPC only): a request line may start with "@<decimal id> "; every reply to
// it then carries "id":<id>, so the Python side can reject replies that belong to another request. The startup
// "ready" line carries no id. Requests without a prefix still work (replies then carry no id).
//
// Output telemetry is derived ONLY from the sketch's own GPIO/PCA9685 writes (trace hook), integrated over the
// RUN window: led_on[r*4+c] = fraction of the window during which physical LED (row r, col c) was driven
// (row pin HIGH and column sink duty 1 - pca/4095, per the sketch's "active-low" comments).
#include <Arduino.h>
#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace mock {
uint64_t now_us = 0;
int pin_level[64] = {0};
}
MockSerial Serial;

#ifndef MEDT_SKETCH
#error "MEDT_SKETCH must name the vendored sketch path"
#endif
#include MEDT_SKETCH  // defines setup(), loop(), depthGrid, brightnessGrid, rowPins, colChannels, ...

namespace {
const size_t MAX_LINE = 16384;     // bounded request size
const size_t TAIL = 32;            // bounded trace tail per reply
const uint64_t MAX_RUN_US = 10ULL * 1000 * 1000;  // at most 10 s virtual per RUN

struct Ev { uint64_t t; char k; int ch; int v; };
std::vector<Ev> tail;
uint64_t n_gpio = 0, n_pca = 0, n_freq = 0;
int row_lv[64] = {0};
int col_val[16];
double led_on[4][4];
uint64_t last_t = 0, window_t0 = 0;

void integrate(uint64_t now) {
  uint64_t dt = now - last_t;
  if (dt) {
    for (int r = 0; r < num_rows; r++) {
      if (!row_lv[rowPins[r]]) continue;
      for (int c = 0; c < num_cols; c++) led_on[r][c] += (double)dt * (1.0 - col_val[colChannels[c]] / 4095.0);
    }
  }
  last_t = now;
}

void reset_window() {
  integrate(mock::now_us);
  for (auto& row : led_on) for (double& x : row) x = 0;
  window_t0 = mock::now_us;
  tail.clear();
}
}  // namespace

void mock::on_event(char k, int ch, int v) {
  integrate(mock::now_us);
  if (k == 'g') { n_gpio++; if (ch >= 0 && ch < 64) row_lv[ch] = v; }
  else if (k == 'p') { n_pca++; if (ch >= 0 && ch < 16) col_val[ch] = v; }
  else n_freq++;
  if (tail.size() >= TAIL) tail.erase(tail.begin());
  tail.push_back({mock::now_us, k, ch, v});
}

static std::string g_id;  // id of the request being answered ("" = none)

static std::string idf() { return g_id.empty() ? std::string() : ",\"id\":" + g_id; }

static void reply_state(const char* cmd, uint64_t loops) {
  integrate(mock::now_us);
  double win = (double)(mock::now_us - window_t0);
  std::ostringstream o;
  o << "{\"ok\":true,\"cmd\":\"" << cmd << "\"" << idf() << ",\"now_us\":" << mock::now_us << ",\"window_us\":" << (uint64_t)win
    << ",\"loops\":" << loops << ",\"depth\":[";
  for (int i = 0; i < num_LED; i++) o << (i ? "," : "") << depthGrid[i];
  o << "],\"blink\":[";
  for (int i = 0; i < num_LED; i++) o << (i ? "," : "") << (int)brightnessGrid[i];
  o << "],\"led_on\":[";
  for (int r = 0; r < num_rows; r++)
    for (int c = 0; c < num_cols; c++) {
      char buf[32];
      std::snprintf(buf, sizeof buf, "%.6f", win > 0 ? led_on[r][c] / win : 0.0);
      o << ((r || c) ? "," : "") << buf;
    }
  o << "],\"events\":{\"gpio\":" << n_gpio << ",\"pca\":" << n_pca << ",\"freq\":" << n_freq << "}"
    << ",\"rx_pending\":" << Serial.rx.size() << ",\"input_index\":" << inputIndex
    << ",\"discarding\":" << (discardInputPacket ? "true" : "false") << ",\"tail\":[";
  for (size_t i = 0; i < tail.size(); i++)
    o << (i ? "," : "") << "[" << tail[i].t << ",\"" << tail[i].k << "\"," << tail[i].ch << "," << tail[i].v << "]";
  o << "]}";
  std::cout << o.str() << std::endl;
}

static void reply_error(const std::string& msg) {
  std::cout << "{\"ok\":false,\"error\":\"" << msg << "\"" << idf() << "}" << std::endl;
}

int main() {
  std::ios::sync_with_stdio(false);
  for (int& v : col_val) v = 4095;
  setup();
  reset_window();
  std::cout << "{\"ok\":true,\"cmd\":\"ready\",\"num_led\":" << num_LED << ",\"rows\":" << num_rows
            << ",\"cols\":" << num_cols << ",\"now_us\":" << mock::now_us << "}" << std::endl;
  std::string line;
  while (std::getline(std::cin, line)) {
    g_id.clear();
    if (line.size() > MAX_LINE) { reply_error("request too long"); continue; }
    if (!line.empty() && line.back() == '\r') line.pop_back();
    std::istringstream in(line);
    std::string cmd;
    in >> cmd;
    if (!cmd.empty() && cmd[0] == '@') {
      std::string id = cmd.substr(1);
      if (id.empty() || id.size() > 18 || id.find_first_not_of("0123456789") != std::string::npos) {
        reply_error("bad request id");
        continue;
      }
      g_id = id;
      cmd.clear();
      in >> cmd;
    }
    if (cmd == "QUIT") { std::cout << "{\"ok\":true,\"cmd\":\"quit\"" << idf() << "}" << std::endl; return 0; }
    if (cmd == "STATE") { reply_state("state", 0); continue; }
    if (cmd == "RX") {
      unsigned long long t0 = 0; double byte_us = 0; std::string hex;
      in >> t0 >> byte_us >> hex;
      if (!in || hex.size() % 2 || byte_us < 0) { reply_error("bad RX"); continue; }
      size_t n = hex.size() / 2;
      bool okhex = true;
      std::vector<std::pair<uint64_t, uint8_t>> items;  // Phase 3.7: parse everything first, then queue (atomic)
      for (size_t i = 0; i < n; i++) {
        unsigned v;
        if (std::sscanf(hex.c_str() + 2 * i, "%2x", &v) != 1) { okhex = false; break; }
        uint64_t at = (uint64_t)t0 + (uint64_t)((double)(i + 1) * byte_us + 0.5);
        items.emplace_back(at, (uint8_t)v);
      }
      if (!okhex) { reply_error("bad hex"); continue; }
      for (auto& it : items) Serial.rx.push_back(it);
      std::cout << "{\"ok\":true,\"cmd\":\"rx\"" << idf() << ",\"queued\":" << n << ",\"rx_pending\":" << Serial.rx.size() << "}" << std::endl;
      continue;
    }
    if (cmd == "RXV") {
      std::string hex;
      in >> hex;
      if (!in || hex.size() % 2) { reply_error("bad RXV"); continue; }
      size_t n = hex.size() / 2;
      std::vector<std::pair<uint64_t, uint8_t>> items;
      bool ok = true;
      uint64_t prev = Serial.rx.empty() ? 0 : Serial.rx.back().first;
      for (size_t i = 0; i < n; i++) {
        unsigned v; unsigned long long at;
        if (std::sscanf(hex.c_str() + 2 * i, "%2x", &v) != 1 || !(in >> at) || at < prev) { ok = false; break; }
        prev = at;
        items.emplace_back((uint64_t)at, (uint8_t)v);
      }
      if (!ok) { reply_error("bad RXV (hex, count or non-monotonic times)"); continue; }
      for (auto& it : items) Serial.rx.push_back(it);
      std::cout << "{\"ok\":true,\"cmd\":\"rxv\"" << idf() << ",\"queued\":" << n << ",\"rx_pending\":" << Serial.rx.size() << "}" << std::endl;
      continue;
    }
    if (cmd == "RUN") {
      unsigned long long until = 0;
      in >> until;
      if (!in) { reply_error("bad RUN"); continue; }
      if (until > mock::now_us + MAX_RUN_US) { reply_error("RUN span exceeds 10 s"); continue; }
      reset_window();
      uint64_t loops = 0;
      while (mock::now_us < until) {
        uint64_t before = mock::now_us;
        loop();
        loops++;
        if (mock::now_us == before) mock::now_us += 1;  // never spin without time advancing
      }
      reply_state("run", loops);
      continue;
    }
    reply_error("unknown command");
  }
  return 0;
}
