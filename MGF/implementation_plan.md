# MGF Radar V2 — Full Project Overhaul (Final Plan v3)

Complete rewrite of all three tiers: Protocol, Firmware (Stator + Rotor), and Python Host GUI.

## Decisions Locked In

| Decision | Choice |
|----------|--------|
| **GUI Framework** | PySide6 with VisPy (Hardware-accelerated) |
| **Language** | Full English (code, comments, UI, logs) |
| **Multi-client TCP** | No — single client |
| **Ethernet** | Seamless auto-detect: direct-connect OR via switch/router |
| **RS485 topology** | Full-duplex (4× MAX3485), DE pins permanently driven |
| **RS485 baud rate** | 8 Mbps |
| **RS485 framing** | No COBS — fixed-size sync word + CRC32 |
| **Data fusion** | Rotor-side — stator streams encoder, rotor fuses with ADC |
| **Sample streaming** | Individual samples (no 32-sample blocks) |
| **ADS1263 library** | UNTOUCHED |
| **Pin assignments** | FROZEN |

---

## Architectural Revolution: Full-Duplex Rotor-Side Fusion

> [!IMPORTANT]
> This is the single biggest change in the overhaul. It eliminates the entire clock synchronization subsystem and gives each ADC sample its own encoder position.

### What Gets Deleted

| Component | Location | Why |
|-----------|----------|-----|
| `findEncoderAtTime()` | stator.cpp:315-332 | Rotor already has encoder value |
| `enc_history[64]` | stator.cpp:117-118 | No need for temporal lookup |
| `encoder_history_crit_sec` | stator.cpp:119 | No history to protect |
| `history_timer_callback()` | stator.cpp:305-313 | No history to update |
| `avg_offset` / `first_sync` | stator.cpp:121-122 | No clock sync needed |
| `FIXED_TRANSMISSION_DELAY` | stator.cpp:124 | No delay compensation |
| `PKT_TYPE_SYNC_RES` / `SyncResPacket` | protocol.h | Sync protocol removed |
| `CMD_SYNC_REQ` | protocol.h | Sync protocol removed |
| COBS encode/decode (both files) | rotor.cpp, stator.cpp | Replaced by sync-word framing |
| `DataBlock` (32-sample batch) | protocol.h | Individual samples now |
| DE pin toggling logic | both files | Full-duplex = always active |

### New Data Flow

```
┌────────────────────┐     FULL-DUPLEX 8 Mbps RS485     ┌────────────────────┐
│      STATOR        │                                    │       ROTOR        │
│                    │                                    │                    │
│  PIO Encoder ──────┼──── Encoder Stream (10 kHz) ───►  │  ── Encoder Cache  │
│                    │──── Commands ──────────────────►   │                    │
│                    │                                    │  ADS1263 ADC       │
│  TCP ◄─────────────┼◄─── Fused Samples ───────────────┼── Fusion Logic     │
│                    │◄─── ACK / Status ────────────────  │                    │
└────────────────────┘                                    └────────────────────┘

Rotor continuously receives encoder positions.
When ADC fires DRDY → Rotor grabs latest encoder → Sends {adc, encoder} back.
Stator just forwards to TCP. No temporal math needed.
```

### RS485 Packet Format (No COBS)

```
┌──────────┬──────┬────────────────────┬──────────┐
│  SYNC    │ TYPE │     PAYLOAD        │   CRC32  │
│  0xAA55  │ 1B   │  (fixed per type)  │   4B     │
│  2 bytes │      │                    │          │
└──────────┴──────┴────────────────────┴──────────┘

Stator → Rotor (TX line, always active):
  ENC_UPDATE (11B):  [AA55][01][encoder_pos:i32][seq:u16][CRC32]
                     Sent every 100µs (10 kHz). 11 bytes × 10µs = 0.11ms. 
                     Link utilization: 1.1%

  COMMAND (13B):     [AA55][02][cmd_seq:u8][cmd:u8][param:u32][CRC32]
                     On-demand from host.

Rotor → Stator (TX line, always active):
  FUSED_SAMPLE (18B): [AA55][10][adc_value:i32][encoder:i32][adc_status:u8][data_type:u8][CRC32]
                      One per ADC sample. At 38.4k SPS: 18 × 38400 = 691,200 B/s = 5.53 Mbps.
                      Link utilization at 8 Mbps: 69% ← fits!

  ACK (9B):          [AA55][11][cmd_seq:u8][status:u8][CRC32]

  STATUS (19B):      [AA55][12][err_cnt:u16][sample_cnt:u32][uptime:u32][adc_state:u8][CRC32]
                     Every 500ms.
```

### Bandwidth Budget at 8 Mbps

| Direction | Packet | Rate | Bytes/s | % of 8 Mbps |
|-----------|--------|------|---------|-------------|
| Stator→Rotor | ENC_UPDATE | 10 kHz | 110,000 | 1.1% |
| Stator→Rotor | COMMAND | ~10/s | 130 | 0.0% |
| Rotor→Stator | FUSED_SAMPLE | 38,400/s | 691,200 | **69.1%** |
| Rotor→Stator | STATUS | 2/s | 38 | 0.0% |
| **Total Stator→Rotor** | | | **110,130** | **1.1%** |
| **Total Rotor→Stator** | | | **691,238** | **69.1%** |

> [!NOTE]
> At the maximum ADC rate (38,400 SPS), rotor→stator uses 69% of the 8 Mbps link. At the typical 2400 SPS, it's only 4.3%. Plenty of headroom.

### Desync Recovery

Without COBS, the receiver needs to handle byte-level misalignment:

```cpp
// Receiver state machine:
enum RxState { WAIT_SYNC_1, WAIT_SYNC_2, WAIT_PAYLOAD, VALIDATE };

// 1. Scan for 0xAA, then 0x55
// 2. Read TYPE byte → determines payload length (fixed per type)
// 3. Read payload + CRC32
// 4. Validate CRC over [TYPE + PAYLOAD]
// 5. If CRC fails: back to WAIT_SYNC_1, scan forward
```

DMA approach: DMA fills a ring buffer continuously. Software parser reads from ring buffer using read pointer. No byte-level interrupts needed.

---

## Phase 1: Protocol V2 — Shared Definitions

### Files Changed

#### [NEW] `include/mgf_protocol.h`

Single source of truth for entire protocol. Contains:

- `MGF_PROTOCOL_VERSION 2`
- RS485 packet types and structs (above)
- TCP packet types and structs:
  ```cpp
  // TCP TLV Wrapper
  struct TcpHeader {
      uint16_t magic;     // 0xA55A
      uint16_t length;    // payload length
      uint8_t  type;      // TcpPacketType
      uint16_t sequence;
  };
  // Wire: [TcpHeader][payload][CRC32 of header+payload]

  // TCP Payload Types
  struct TcpFusedSample {   // forwarded from rotor, per-sample
      int32_t  adc_value;
      int32_t  encoder;
      uint8_t  adc_status;
      uint8_t  data_type;
  };
  struct TcpEncoderUpdate { // periodic encoder-only updates
      uint32_t timestamp;
      int32_t  encoder;
  };
  struct TcpStatus {        // stator health report
      uint32_t uptime_ms;
      float    motor_speed_hz;
      int32_t  encoder_position;
      uint16_t encoder_ppr;
      uint8_t  rotor_online;
      uint16_t rs485_error_count;
      uint16_t rotor_error_count;
      uint16_t tcp_queue_depth;
  };
  struct TcpHello {
      uint8_t  protocol_version;
      uint32_t capabilities;
      char     client_id[16];
  };
  struct TcpHelloAck {
      uint8_t  protocol_version;
      uint32_t capabilities;
      uint16_t encoder_ppr;
      uint8_t  adc_gain;
      uint8_t  adc_rate;
      uint8_t  adc_filter;
      float    motor_speed_hz;
  };
  struct TcpHeartbeat {
      uint32_t timestamp;
      uint16_t sequence;
  };

  // Command packet (TCP → Stator, or RS485 → Rotor)
  struct CmdPacket {
      uint8_t  type;        // PKT_TYPE_CMD
      uint8_t  seq;
      uint8_t  cmd;
      uint32_t param_raw;
      uint32_t crc;
  };
  #define CMD_PARAM_FLOAT(p)  (*(float*)&(p).param_raw)
  #define CMD_PARAM_U8(p)     ((uint8_t)(p).param_raw)
  #define CMD_PARAM_U16(p)    ((uint16_t)(p).param_raw)
  ```
- All command enums (existing + new):
  - `CMD_SET_ENCODER_PPR  0x24`
  - `CMD_SPEED_RAMP       0x25`
  - `CMD_SET_SCAN_CHANNELS 0x26`
  - `CMD_PAUSE_STREAM     0x30`
  - `CMD_RESUME_STREAM    0x31`
- `static_assert` for every packed struct size

#### [DELETE] `include/protocol.h`

#### [MODIFY] [crc.h](file:///c:/Users/Xil/Desktop/MGF/include/crc.h)

- Proper `inline` to avoid ODR issues
- Add `crc32_update()` for streaming calculation

---

## Phase 2: Shared Utilities

### Files Changed

#### [NEW] `include/rs485_framing.h`

Fixed-size packet framing (replaces COBS). Sync-word scanner + CRC validator:

```cpp
#pragma once
#define RS485_SYNC_WORD 0xAA55

// Packet type → payload size lookup
constexpr size_t rs485_payload_size(uint8_t type);

// Frame builder: prepends sync word, appends CRC
size_t rs485_frame(uint8_t type, const void* payload, size_t len, uint8_t* out);

// Ring buffer parser: scans for sync, validates CRC, returns decoded packets
class RS485Parser {
    uint8_t* _ring_buf;
    size_t   _ring_size;
    size_t   _read_pos;
public:
    RS485Parser(uint8_t* buf, size_t size);
    void set_write_pos(size_t pos);  // updated from DMA write pointer
    
    using PacketCallback = void(*)(uint8_t type, const uint8_t* payload, size_t len);
    void parse(PacketCallback cb);   // call repeatedly from loop()
};
```

#### [NEW] `include/rs485_dma.h`

DMA UART setup for RP2040. Used by both stator and rotor:

```cpp
class RS485DMA {
public:
    void begin(uart_inst_t* uart, uint baud, uint tx_pin, uint rx_pin,
               uint de_tx_pin, uint de_rx_pin);
    
    // RX: returns current DMA write position in ring buffer
    uint8_t* rx_buffer();
    size_t   rx_buffer_size();
    size_t   rx_write_pos();
    
    // TX: non-blocking DMA send
    bool send(const uint8_t* data, size_t len);  // false if busy
    void send_blocking(const uint8_t* data, size_t len);
    bool is_tx_busy();
};
```

#### [NEW] `include/spsc_queue.h`

Lockless SPSC ring buffer for inter-core communication:

```cpp
template<typename T, uint16_t N>
class SPSCQueue {
    T _buf[N];
    volatile uint16_t _head{0};
    volatile uint16_t _tail{0};
public:
    bool push(const T& item);
    bool pop(T& item);
    uint16_t count() const;
    bool empty() const;
    bool full() const;
};
```

---

## Phase 3: Rotor Firmware Rewrite

Full rewrite of [rotor.cpp](file:///c:/Users/Xil/Desktop/MGF/src/rotor.cpp). **Dramatically simplified** — rotor now receives encoder positions and fuses locally.

### New Rotor Architecture

```
┌─────────────────────────────────────────────────────┐
│                    ROTOR (single core)               │
│                                                      │
│  RS485 RX DMA ──► RS485Parser ──┬─► Encoder Cache   │
│                                  └─► Command Handler │
│                                                      │
│  ADS1263 ──► onDataReady() ──► Fuse(adc, encoder)   │
│                                  │                   │
│                           RS485 TX DMA ◄─┘           │
│                                                      │
│  Every 500ms: send StatusPacket via TX               │
└─────────────────────────────────────────────────────┘
```

### Key Changes

1. **Encoder cache**: simple `volatile int32_t latest_encoder` updated from RS485 RX stream
2. **Fusion in `onDataReady()`**: when ADC fires, grab `latest_encoder`, build `FusedSample`, send immediately
3. **No batching**: each sample is sent individually as a 18-byte RS485 packet
4. **No COBS**: uses `rs485_framing.h` sync-word + CRC
5. **No DE toggling**: TX DE pin permanently HIGH in `setup()`
6. **Invalid commands**: motor/servo/pulse/alarm return `ACK_INVALID_CMD`
7. **Adaptive error thresholds**: lookup table indexed by rate setting
8. **Status telemetry**: `StatusPacket` every 500ms

### Estimated Size: ~250 lines (down from 363)

#### [MODIFY] [rotor.cpp](file:///c:/Users/Xil/Desktop/MGF/src/rotor.cpp) — full rewrite

---

## Phase 4: Stator Firmware Rewrite

Full rewrite of [stator.cpp](file:///c:/Users/Xil/Desktop/MGF/src/stator.cpp). **Massively simplified** — no more temporal synchronization.

### New Stator Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    STATOR                                     │
│                                                              │
│  CORE 0 (Comms):                                             │
│    PIO Encoder ──► Timer (100µs) ──► RS485 TX: ENC_UPDATE    │
│    RS485 RX DMA ──► RS485Parser ──► FusedSample ──► TCP Queue│
│    TCP Commands ──► CRC validate ──► Route:                  │
│                        ├─ Local (motor/servo) → SharedState  │
│                        └─ Remote (ADC) → RS485 TX            │
│    Heartbeat Timer (1s) ──► TCP Queue: StatusPacket           │
│    DHCP client/server auto-detect                            │
│    mDNS responder                                            │
│                                                              │
│  CORE 1 (Motor & LEDs):                                      │
│    SharedState ──► FastAccelStepper                          │
│    SharedState ──► Servo/Pulse/Alarm GPIO                    │
│    NeoPixel status LEDs                                      │
│                                                              │
│  Inter-core: SPSCQueue (lockless) + SharedState (volatiles)  │
└──────────────────────────────────────────────────────────────┘
```

### What's Eliminated

- `findEncoderAtTime()` — **deleted**
- `enc_history[64]` — **deleted**
- `encoder_history_crit_sec` — **deleted**
- `history_timer_callback()` — **deleted**
- `avg_offset` / `first_sync` / `sync_sent_time` — **deleted**
- `FIXED_TRANSMISSION_DELAY` — **deleted**
- `processRotorPacket()` sync handling — **deleted**
- COBS encode/decode — **deleted**
- DE pin toggling — **deleted**
- `system_crit_sec` for TCP queue — **replaced with lockless SPSCQueue**

### What's New

1. **Encoder streaming timer**: repeating timer every 100µs, sends `ENC_UPDATE` packet via RS485 TX DMA
2. **TCP TLV framing**: length-prefixed packets instead of magic-number scanning
3. **CRC validation on TCP commands**: verify before dispatch
4. **Handshake**: on new TCP client, send `HelloAckPacket`
5. **Heartbeat**: every 1s, send `TcpStatus` with uptime, errors, motor speed, rotor status
6. **Seamless Ethernet**: 
   - Boot → try DHCP client (5s timeout) → success? use router IP : fallback to link-local + DHCP server
   - mDNS always active (`mgf-stator.local`)
7. **Configurable encoder PPR**: variable instead of `#define`
8. **Speed ramp**: Core 1 manages acceleration profiles
9. **Rotor online detection**: if no `FusedSample` received for >1s, mark rotor offline

### Estimated Size: ~500 lines (down from 666)

#### [MODIFY] [stator.cpp](file:///c:/Users/Xil/Desktop/MGF/src/stator.cpp) — full rewrite

#### [MODIFY] [dhcp_server.h](file:///c:/Users/Xil/Desktop/MGF/include/dhcp_server.h)

- Zero-initialize `_leases` array
- Remove `Serial.print` debug lines
- Only activated in link-local fallback mode

---

## Phase 5: Python GUI — PySide6 & VisPy Rewrite

Full rewrite to PySide6 and VisPy with modular architecture.

### File Structure

```
src/
├── radarMGF.py              # Entry point
├── mgf/
│   ├── __init__.py
│   ├── protocol.py          # Protocol V2 TLV parser, CRC, structs
│   ├── connection.py        # TCP client, discovery, reconnect, heartbeat
│   ├── data_engine.py       # Circular buffers, recording, NumPy management
│   ├── analysis.py          # FFT, envelope, peaks, bearing freqs, TIR
│   ├── settings.py          # JSON persistence
│   ├── session.py           # Session save/load/replay
│   └── ui/
│       ├── __init__.py
│       ├── main_window_vispy.py # PySide6/VisPy layout, themes, keyboard shortcuts
│       ├── control_panel.py # Network, motor, ADC, servo controls
│       ├── plot_radar.py    # Polar view + peak hold + run-out
│       ├── plot_linear.py   # Time domain + cursors + annotations
│       ├── plot_fft.py      # FFT + peak labels + bearing markers
│       ├── plot_waterfall.py# Spectrogram (heat map)
│       ├── plot_orbit.py    # X-Y orbit plot
│       ├── status_bar.py    # Connection quality, SPS, rotor status
│       ├── balance.py       # Balance assistant wizard
│       └── ramp_editor.py   # Speed ramp profile editor
```

### Protocol Changes (Python Side)

The Python parser now handles TLV frames instead of raw magic-number scanning:
```python
class ProtocolV2Parser:
    def parse(self, buffer: bytearray) -> list[Packet]:
        # Read TcpHeader (7 bytes)
        # Read payload (header.length bytes)  
        # Read CRC32 (4 bytes)
        # Validate CRC over header+payload
        # Dispatch by type
```

Individual `FusedSample` packets instead of 32-sample `TcpAdcPacket`:
- Each packet = 1 sample with its own encoder value
- No more batch unpacking loop
- Much simpler data flow

### All Features (20+)

**Connection**: seamless discovery (mDNS → UDP → direct), handshake, heartbeat, auto-reconnect, connection quality meter

**Plots**: polar radar (with peak hold, run-out), time domain (with cursors), FFT/order analysis (with peak labels, bearing markers), waterfall/spectrogram, orbit plot

**Analysis**: FFT peak detection (1X, 2X labels), run-out/TIR, bearing defect calculator, envelope analysis (Hilbert), balance assistant

**Control**: motor speed, speed ramp editor, configurable PPR, multi-channel scanning, ADC config, servo/pulse/alarm

**Data**: CSV recording, data replay, session save/load, annotations, screenshot/export

**UX**: dark/light theme, settings persistence, keyboard shortcuts, status bar

#### [DELETE] [radarMGF.py](file:///c:/Users/Xil/Desktop/MGF/src/radarMGF.py) — replaced by module structure
#### [NEW] `src/radarMGF.py` — slim entry point  
#### [NEW] `src/mgf/` — 12 module files

---

## Phase 6: Advanced Analysis Features

- `analysis.py`: FFT peaks, envelope (Hilbert), bearing frequency calculator, TIR
- `ui/balance.py`: single-plane balance wizard with vector diagram
- `ui/plot_waterfall.py`: VisPy heat series spectrogram
- `ui/plot_orbit.py`: X-Y Lissajous from multi-channel data

---

## Phase 7: Data Management

- `session.py`: `.mgf` session format (JSON metadata + binary data)
- `data_engine.py`: replay engine, pre-allocated NumPy circular buffers
- Annotations: mark angles/timestamps with text, saved with session

---

## Phase 8: Cleanup & Verification

#### [MODIFY] [README.md](file:///c:/Users/Xil/Desktop/MGF/README.md) — full rewrite for V2
#### [MODIFY] [todo_list.md](file:///c:/Users/Xil/Desktop/MGF/todo_list.md) — archive V1, fresh V2
#### [MODIFY] [analysis_report.md](file:///c:/Users/Xil/Desktop/MGF/analysis_report.md) — update
#### [MODIFY] [platformio.ini](file:///c:/Users/Xil/Desktop/MGF/platformio.ini) — clean up, English comments

### Verification

**Automated:**
1. `pio run -e rotor` + `pio run -e stator` — zero errors
2. `static_assert` on all packed struct sizes
3. CRC32 consistency: Python `zlib.crc32()` vs firmware `crc32()`
4. RS485 framing round-trip test: frame → parse → validate
5. TLV parser test: known byte sequences → correct decoding

**Manual:**
1. Direct-connect Ethernet → auto-discovery → connection
2. Via switch/router → DHCP → mDNS → connection
3. ADC stream at various rates → all plots update
4. Motor control + emergency stop
5. Disconnect/reconnect cycle → no crash, auto-recover
6. Record → save session → reload → replay
7. Compare radar smoothness at high RPM vs V1 (angular resolution improvement)

---

## Complete File Map

| Action | File | Phase | Lines (est) |
|--------|------|-------|-------------|
| **NEW** | `include/mgf_protocol.h` | 1 | ~250 |
| **NEW** | `include/rs485_framing.h` | 2 | ~120 |
| **NEW** | `include/rs485_dma.h` | 2 | ~100 |
| **NEW** | `include/spsc_queue.h` | 2 | ~60 |
| **NEW** | `src/mgf/__init__.py` | 5 | ~5 |
| **NEW** | `src/mgf/protocol.py` | 5 | ~200 |
| **NEW** | `src/mgf/connection.py` | 5 | ~300 |
| **NEW** | `src/mgf/data_engine.py` | 5 | ~250 |
| **NEW** | `src/mgf/analysis.py` | 5-6 | ~350 |
| **NEW** | `src/mgf/settings.py` | 5 | ~80 |
| **NEW** | `src/mgf/session.py` | 7 | ~200 |
| **NEW** | `src/mgf/ui/__init__.py` | 5 | ~5 |
| **NEW** | `src/mgf/ui/main_window_vispy.py` | 5 | ~300 |
| **NEW** | `src/mgf/ui/control_panel.py` | 5 | ~350 |
| **NEW** | `src/mgf/ui/plot_radar.py` | 5 | ~200 |
| **NEW** | `src/mgf/ui/plot_linear.py` | 5 | ~150 |
| **NEW** | `src/mgf/ui/plot_fft.py` | 5 | ~200 |
| **NEW** | `src/mgf/ui/plot_waterfall.py` | 6 | ~150 |
| **NEW** | `src/mgf/ui/plot_orbit.py` | 6 | ~120 |
| **NEW** | `src/mgf/ui/status_bar.py` | 5 | ~100 |
| **NEW** | `src/mgf/ui/balance.py` | 6 | ~250 |
| **NEW** | `src/mgf/ui/ramp_editor.py` | 5 | ~150 |
| **DELETE** | `include/protocol.h` | 1 | — |
| **REWRITE** | `src/radarMGF.py` | 5 | ~50 |
| **REWRITE** | `src/rotor.cpp` | 3 | ~250 |
| **REWRITE** | `src/stator.cpp` | 4 | ~500 |
| **MODIFY** | `include/crc.h` | 1 | ~70 |
| **MODIFY** | `include/dhcp_server.h` | 4 | ~240 |
| **MODIFY** | `README.md` | 8 | ~80 |
| **MODIFY** | `todo_list.md` | 8 | ~30 |
| **MODIFY** | `analysis_report.md` | 8 | ~50 |
| **MODIFY** | `platformio.ini` | 8 | ~40 |
| **UNTOUCHED** | `lib/ADS1263/*` (11 files) | — | — |

**Total: ~4,630 lines of new/rewritten code across 30 files**
