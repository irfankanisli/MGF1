# Data Flow Simulation — Full-Duplex Rotor-Side Fusion

Tracing through every scenario to validate the architecture before writing code.

---

## System State at Boot

```
STATOR                                    ROTOR
────────                                  ──────
Core 0: setup()                           setup()
  - RS485 DMA init (TX always enabled)      - RS485 DMA init (TX always enabled)
  - PIO encoder init                        - ADS1263 begin() → starts init state machine
  - W5500 Ethernet init                     - latest_encoder = 0
  - Start encoder stream timer (100µs)      - encoder_valid = false
  - Watchdog enable                         - encoder_last_update = 0
                                            - Watchdog enable
Core 1: setup1()
  - Motor init
  - LED init
```

---

## Scenario 1: Boot — No Host, No ADC Data Yet

**Timeline (first 500ms after power-on):**

```
Time    STATOR (Core 0)              RS485 TX→          RS485 ←RX         ROTOR
─────   ────────────────             ────────            ────────          ──────
0ms     setup() begins                                                    setup() begins
                                                                          ADS1263.begin() → INIT_START
50ms    Ethernet init done                                                ADS1263 state: RESET_WAIT
        Encoder timer starts
        
100µs   Timer fires:                                                      
        enc = getRealEncoder()                                            
        Build ENC_UPDATE packet       ──[AA55][01]──►                     
        DMA TX start                  ──[enc:i32]──►                      
                                      ──[seq:u16]──►                      
                                      ──[CRC32]────►    DMA RX ring buf   RS485Parser.parse()
                                                        ← parse packet    latest_encoder = enc
                                                                          encoder_valid = true
                                                                          encoder_last_update = millis()
                                                                          
200µs   Timer fires again             ──[ENC_UPDATE]──►                   Update latest_encoder
300µs   Timer fires again             ──[ENC_UPDATE]──►                   Update latest_encoder
...     (continues every 100µs)

~200ms                                                                    ADS1263 init complete!
                                                                          onInitComplete() callback
                                                                          ads.startContinuous()
                                                                          
~201ms                                                                    First DRDY from ADS1263
                                                                          onDataReady() fires:
                                                                            enc = latest_encoder  ← VALID!
                                                                            build FusedSample
                                      ◄──[AA55][10]───                    DMA TX: FusedSample
                                      ◄──[adc][enc]───                    
                                      ◄──[status]─────                    
                                      ◄──[CRC32]──────
        RS485Parser.parse()
        FusedSample received
        → push to TCP queue
        But no TCP client! → queue drains to nothing (or drops)
```

> [!NOTE]
> **No problem here.** Rotor receives ~2000 encoder updates before ADC is ready. By the time `onDataReady()` first fires, `latest_encoder` is well-established and fresh.

---

## Scenario 2: ADC Running, But NO Encoder Stream (Stator Not Connected)

**What if rotor powers on alone, or RS485 cable disconnected?**

```
ROTOR (standalone):
  - RS485 RX DMA running, but ring buffer stays empty
  - ADS1263 initializes, starts continuous mode
  - onDataReady() fires every 417µs (at 2400 SPS)
  
  Problem: latest_encoder = 0, encoder_valid = false
  
  Option A: Send fused samples with encoder=0
    → Host sees all points at angle 0° → confusing but not crash
    
  Option B: Send fused samples with a STALE flag
    → Host can display "Encoder: OFFLINE" and still show ADC values in linear plot
    
  Option C: Don't send fused samples at all until encoder is valid
    → Host sees nothing → user thinks hardware is broken
```

**Decision: Option B** — Always send data, but include validity flags:

```cpp
struct FusedSamplePacket {  // RS485: Rotor → Stator
    uint16_t sync;          // 0xAA55
    uint8_t  type;          // 0x10
    int32_t  adc_value;
    int32_t  encoder;
    uint8_t  adc_status;    // ADC status byte
    uint8_t  data_type;     // 0=RAW, 1=Voltage
    uint8_t  flags;         // NEW: bit 0 = encoder_valid, bit 1 = encoder_stale
    uint32_t crc;
};
// Total: 2+1+4+4+1+1+1+4 = 18 bytes ← same size, flags replaces padding
```

**Staleness detection at rotor:**
```cpp
// In loop():
if (encoder_valid && (millis() - encoder_last_update > 500)) {
    encoder_stale = true;  // Haven't received encoder update in 500ms
}

// In onDataReady():
uint8_t flags = 0;
if (encoder_valid) flags |= 0x01;
if (encoder_stale) flags |= 0x02;
```

---

## Scenario 3: Normal Operation — Steady State at 2400 SPS

```
Time     STATOR                    RS485 TX→    RS485 ←RX    ROTOR
─────    ────────                  ────────     ────────     ──────
0µs      Timer: ENC_UPDATE #1     ──11B──►                  
                                               Parse→       latest_encoder = 1234
                                                            
100µs    Timer: ENC_UPDATE #2     ──11B──►
                                               Parse→       latest_encoder = 1235

200µs    Timer: ENC_UPDATE #3     ──11B──►
                                               Parse→       latest_encoder = 1236

300µs    Timer: ENC_UPDATE #4     ──11B──►
                                               Parse→       latest_encoder = 1237

~417µs                                                       ADC DRDY fires!
                                                             onDataReady():
                                                               enc = latest_encoder = 1237
                                                               build FusedSample
                                  ◄──18B───                  TX: {adc=0x12345678, enc=1237}
                                  
         RS485Parser.parse()
         Got FusedSample!
         Wrap in TLV TCP header
         Push to TCP queue
         
         TCP send loop:
         [MAGIC][LEN][TYPE][SEQ][adc|enc|status|flags][CRC]
         → client.write()

400µs    Timer: ENC_UPDATE #5     ──11B──►
500µs    Timer: ENC_UPDATE #6     ──11B──►
...
~834µs                                                       ADC DRDY fires!
                                                             enc = latest_encoder = (latest)
                                  ◄──18B───                  TX: FusedSample
```

**Data rates at steady state:**

| Direction | Packet | Rate | Bytes/sec | 8 Mbps Usage |
|-----------|--------|------|-----------|-------------|
| Stator→Rotor | ENC_UPDATE (11B) | 10,000/s | 110,000 | 1.1% |
| Rotor→Stator | FusedSample (18B) | 2,400/s | 43,200 | 0.4% |
| **Total** | | | **153,200** | **1.5%** |

> [!TIP]
> At 2400 SPS, the link is **98.5% idle**. The rotor receives ~4 encoder updates between each ADC sample, so the encoder position is always fresh (at most 100µs old).

---

## Scenario 4: High Speed — 38,400 SPS

**This is the stress test.** Every 26µs, the ADC fires.

```
Time    STATOR TX→     ROTOR                         ROTOR TX→    STATOR RX
────    ──────────     ──────                         ──────────   ──────────
0µs     ENC(11B)→      parse, update enc              
                       
11µs    (TX idle)      ADC DRDY!                      
                       build FusedSample               
                       Check: DMA TX idle? YES
                                                      FusedSample(18B)→
                                                      DMA starts, takes 18µs
                                                      
26µs                   ADC DRDY!                      
                       build FusedSample
                       Check: DMA TX idle? NO! (still sending prev)
                       → Push to TX queue (slot 1)
                       
29µs                                                  DMA complete!
                       Main loop: pop queue slot 1
                                                      FusedSample(18B)→
                                                      
47µs                                                  DMA complete
                       
52µs                   ADC DRDY!
                       DMA idle → send immediately
                                                      FusedSample(18B)→

70µs                                                  DMA complete

78µs                   ADC DRDY!
                       DMA idle → send immediately
                                                      FusedSample(18B)→

96µs                                                  DMA complete

100µs   ENC(11B)→      parse, update enc
                       (enc update interleaves with sample processing)

104µs                  ADC DRDY!
                       DMA idle → send
                                                      FusedSample(18B)→
```

**Key timing analysis:**
```
Sample interval:      26µs (at 38,400 SPS)
TX time per sample:   18µs (at 8 Mbps)
Gap between samples:  26 - 18 = 8µs
Time to build packet: ~1µs (memcpy + CRC at 150MHz)
DMA setup time:       ~0.5µs
```

**The 8µs gap is enough** for packet building + DMA config + queue check. But it's tight — any interruption (like parsing a large encoder update from RX) could cause a queue buildup.

**TX Queue sizing:**
```
At 38.4k SPS:
  - Worst case: main loop stalls for 200µs (watchdog update, LED blink, etc.)
  - Samples generated: 200/26 = ~8 samples queued
  - Queue size needed: 16 slots (2× safety margin)
  
struct TxQueueItem {
    uint8_t data[20];  // max packet size
    uint8_t len;
};
TxQueueItem tx_queue[16];
volatile uint8_t tx_head = 0, tx_tail = 0;
```

> [!WARNING]
> **Design Issue Found:** The `onDataReady()` callback runs inside `ads.update()`, which runs in `loop()`. Building the packet and pushing to queue must be FAST (<5µs). CRC32 calculation on 14 bytes at 150MHz ≈ 0.5µs. ✅ No problem.

---

## Scenario 5: Command Arrives While Streaming

**Host sends "Set Gain = 4x" while ADC is streaming at 2400 SPS:**

```
Time    HOST→TCP        STATOR                  RS485 TX→    ROTOR
────    ────────        ──────                  ────────     ──────
0ms     CmdPacket→      TCP RX: parse TLV
                        CRC check: OK
                        cmd = CMD_SET_GAIN
                        Route: ADC command → forward to rotor
                        
                        Encoder timer fires...
1ms                     Build ENC_UPDATE         ──11B──►
                        But ALSO need to send command!
                        
                        Stator TX queue:
                        [ENC_UPDATE] ← timer pushed this
                        [COMMAND]    ← command handler pushed this
                        
                        Main loop drains queue:
                        1. DMA send ENC_UPDATE   ──11B──►    parse → update enc
                        2. Wait 11µs for DMA
                        3. DMA send COMMAND      ──13B──►    parse → handleCommand()
                                                             ads.setGain(GAIN_4)
                                                             Build ACK packet
                                                 ◄──9B───   TX: ACK(OK)
                        
                        RS485Parser.parse()
                        Got ACK → forward to host? Or just log?
                        
2ms                     Next ENC_UPDATE          ──11B──►    (normal streaming resumes)
```

> [!NOTE]
> Commands interleave naturally with encoder stream. At 1.1% TX utilization, there's no contention. The stator's TX queue handles ordering: timer pushes encoder updates, command handler pushes commands, main loop drains sequentially.

---

## Scenario 6: RS485 Cable Disconnect Mid-Stream

```
Time    STATOR                    ROTOR
────    ────────                  ──────
0ms     Streaming encoder         Streaming fused samples
        Receiving fused samples   Receiving encoder updates
        
50ms    ═══ RS485 CABLE PULLED ═══

51ms    TX: ENC_UPDATE → goes nowhere (no receiver)
        RX: no more FusedSamples arriving
        
        Stator detection:
        - last_rotor_packet_time tracks when we last got data
        - After 1000ms: rotor_online = false
        - StatusPacket to host: rotor_online = 0
        
51ms                              TX: FusedSample → goes nowhere
                                  RX: no more encoder updates
                                  
                                  After 500ms:
                                  encoder_stale = true
                                  FusedSamples now have flags |= 0x02 (STALE)
                                  
                                  After 1000ms:
                                  encoder_valid = false (optional: stop sending entirely)
                                  
1050ms  Host sees:
        StatusPacket: rotor_online = false
        Status bar: "⚠ Rotor Offline"
        Radar plot: freezes (no new data)
        Linear plot: flatlines
        
═══ RS485 CABLE RECONNECTED ═══

1100ms  TX: ENC_UPDATE resumes    RX: encoder updates arrive!
                                  encoder_valid = true
                                  encoder_stale = false
                                  
                                  FusedSamples resume with valid encoder
        RX: FusedSamples resume
        rotor_online = true
        StatusPacket: rotor_online = 1
        Host: "✓ Rotor Online"
```

> [!TIP]
> Recovery is automatic — no handshake needed. The sync-word framing self-recovers within 1-2 packets after cable reconnect.

---

## Scenario 7: Sync Word Desync (Byte Misalignment)

**What if the receiver reads a partial packet on startup or after noise?**

```
ROTOR RX ring buffer after startup (stator was already streaming):

Byte#:  0    1    2    3    4    5    6    7    8    9    10   11   12
Data:   34   AA   55   01   XX   XX   XX   XX   YY   YY   ZZ   ZZ   ZZ

        ↑ garbage (tail end of previous packet)
             ↑ actual packet starts here

Parser state machine:
  State: SCAN_SYNC
  
  Byte 0: 0x34 → not 0xAA → skip
  Byte 1: 0xAA → possible sync byte 1! → state = WAIT_SYNC_2
  Byte 2: 0x55 → sync confirmed! → state = READ_TYPE
  Byte 3: 0x01 → type = ENC_UPDATE → payload_size = 6 (i32 + u16)
  Byte 4-9: read 6 payload bytes
  Byte 10-13: read 4 CRC bytes
  Validate CRC over [type + payload] → PASS ✓
  
  Deliver packet → update encoder
  Back to SCAN_SYNC for next packet
```

**What if 0xAA55 appears in data?**

```
ADC sends raw value = 0x____AA55 as part of a FusedSample
Stator RX parser:

Byte#:  ... 4    5    6    7    8    9    10   ...
Data:   ... AA   55   XX   YY   ...

Parser:
  Byte 4: 0xAA → WAIT_SYNC_2
  Byte 5: 0x55 → sync confirmed! → READ_TYPE
  Byte 6: XX → type = some random value
  Byte 7+: read payload of size for that type
  Byte N: CRC check → FAIL ✗ (99.99999998% chance)
  
  → Discard, back to SCAN_SYNC
  → Next real 0xAA55 sync word found within 20 bytes
  → Re-aligned within 1 packet
```

**False sync probability analysis:**
- `0xAA55` appears in random bytes: 1/65536
- CRC32 passes on garbage: 1/4,294,967,296
- Combined: 1 in 2.8×10^14
- At 38.4k SPS (691kB/s): once every **12,800 years**

---

## Scenario 8: Stator TX Queue — Encoder Stream vs. Commands

**Stator needs a TX queue because timer-driven encoder updates and event-driven commands share one DMA TX channel.**

```cpp
// Stator RS485 TX architecture:

#define STATOR_TX_QUEUE_SIZE 8
struct StatorTxItem {
    uint8_t data[20];   // max(ENC_UPDATE=11, COMMAND=13) = 13
    uint8_t len;
    uint8_t priority;   // 0=normal (encoder), 1=high (command)
};
StatorTxItem stator_tx_queue[STATOR_TX_QUEUE_SIZE];

// Timer callback (every 100µs):
bool encoder_timer_callback(repeating_timer* t) {
    int32_t enc = getRealEncoder();
    EncUpdatePacket pkt = build_enc_update(enc);
    stator_tx_push(pkt, sizeof(pkt), PRIORITY_NORMAL);
    return true;
}

// Command handler (on-demand):
void forward_to_rotor(CmdPacket* cmd) {
    uint8_t framed[20];
    size_t len = rs485_frame(RS485_TYPE_CMD, cmd, sizeof(CmdPacket), framed);
    stator_tx_push(framed, len, PRIORITY_HIGH);
}

// Main loop:
void loop() {
    // ... other work ...
    
    if (!rs485_tx.is_busy() && !stator_tx_queue_empty()) {
        auto item = stator_tx_pop();  // highest priority first
        rs485_tx.send(item.data, item.len);
    }
}
```

**Queue never overflows because:**
- Timer pushes 1 item every 100µs
- DMA sends 1 item in ~13µs (13 bytes at 8 Mbps)
- So queue drains 7× faster than it fills
- Even if main loop runs at 1 kHz (1ms period), only 10 items accumulate per loop

---

## Scenario 9: Host Not Connected — Stator Side

```
STATOR receives FusedSamples from rotor but no TCP client connected.

What happens to the TCP queue?

Option A: Keep pushing to queue → queue fills → overflow → data lost
Option B: Check if client connected before pushing → if not, discard
Option C: Push to queue, but queue discards oldest on overflow

Best: Option B — don't queue if nobody's listening:

void handle_fused_sample(const FusedSamplePacket* pkt) {
    if (!client || !client.connected()) {
        return;  // Discard — nobody to send to
    }
    
    TcpFusedSample tcp_pkt;
    memcpy(&tcp_pkt, pkt, ...);
    tcp_queue.push(tcp_pkt);
}
```

> [!NOTE]
> This is what the current code does (stator.cpp:492-497 clears the queue when no client). Same approach, just cleaner.

---

## Scenario 10: Encoder-Only Updates to Host (ADC Stopped)

**When ADC is stopped (e.g., during calibration or before startContinuous), the host still needs encoder position for the sweep line and display.**

```
ADC stopped → no FusedSamples → no encoder data reaching host
But motor is spinning → user expects to see sweep line moving

Solution: Stator sends TcpEncoderUpdate directly to host every 50ms:

void loop() {
    // ... RS485 handling ...
    
    // Direct encoder update to host (independent of rotor)
    if (client.connected() && millis() - last_enc_tcp > 50) {
        last_enc_tcp = millis();
        TcpEncoderUpdate pkt;
        pkt.timestamp = micros();
        pkt.encoder = getRealEncoder();
        pkt.crc = crc32(...)
        tcp_queue.push(pkt);
    }
}
```

This is independent of the rotor data flow. The host receives:
- `TcpEncoderUpdate` every 50ms → updates sweep line + encoder label
- `TcpFusedSample` per ADC sample → updates all plots with data + encoder

When both are coming, the host uses encoder from FusedSample (more accurate because rotor had the encoder at the instant of ADC conversion). The periodic TcpEncoderUpdate is a fallback for when ADC isn't streaming.

---

## Design Issues Found & Solutions

### Issue 1: `onDataReady()` TX Collision at 38.4k SPS

The callback fires every 26µs. DMA TX takes 18µs. Only 8µs gap.

**Solution: TX ring queue (16 slots)**
```cpp
void onDataReady(const ads1263_data_event_t* event) {
    // Build packet (~1µs)
    FusedSamplePacket pkt;
    pkt.sync = 0xAA55;
    pkt.type = RS485_TYPE_FUSED;
    pkt.adc_value = event->raw_data;
    pkt.encoder = latest_encoder;
    pkt.adc_status = event->status_byte;
    pkt.data_type = current_data_mode;
    pkt.flags = (encoder_valid ? 0x01 : 0) | (encoder_stale ? 0x02 : 0);
    pkt.crc = crc32(&pkt.type, sizeof(pkt) - 6);  // exclude sync + crc
    
    // Push to queue (~0.2µs)
    if (!tx_queue_push(&pkt)) {
        dropped_count++;  // Queue full — sample lost
    }
}

void loop() {
    ads.update();  // may call onDataReady()
    
    // Drain TX queue via DMA
    if (tx_tail != tx_head && !rs485_tx_busy()) {
        rs485_dma_send(tx_queue[tx_tail].data, tx_queue[tx_tail].len);
        tx_tail = (tx_tail + 1) % TX_QUEUE_SIZE;
    }
    
    rs485_parser.parse(handle_incoming);  // process encoder stream + commands
    
    // Status telemetry
    if (millis() - last_status > 500) { ... }
}
```

### Issue 2: Encoder Accuracy Between Updates

Encoder updates arrive every 100µs. ADC can fire anywhere between two updates.

```
Encoder updates:  |----100µs----|----100µs----|
                  enc=1000       enc=1004
                       ↑
                    ADC fires here (50µs after last update)
                    Gets enc=1000 (not the true ~1002)
```

**Solution: Rotor-side interpolation**

The rotor tracks the two most recent encoder values and their arrival times:

```cpp
volatile int32_t enc_prev = 0, enc_curr = 0;
volatile uint32_t enc_prev_time = 0, enc_curr_time = 0;

void on_encoder_update(int32_t encoder) {
    enc_prev = enc_curr;
    enc_prev_time = enc_curr_time;
    enc_curr = encoder;
    enc_curr_time = micros();
    encoder_valid = true;
    encoder_last_update = millis();
    encoder_stale = false;
}

int32_t get_interpolated_encoder() {
    uint32_t now = micros();
    if (enc_curr_time == enc_prev_time) return enc_curr;  // avoid div/0
    
    float t = (float)(now - enc_curr_time) / (float)(enc_curr_time - enc_prev_time);
    // Clamp to [0, 1.5] to avoid wild extrapolation
    if (t > 1.5f) t = 1.5f;
    if (t < 0.0f) t = 0.0f;
    
    return enc_curr + (int32_t)(t * (float)(enc_curr - enc_prev));
}
```

**Angular accuracy improvement:**

| Motor Speed | Without Interpolation | With Interpolation |
|---|---|---|
| 1 Hz | 0.04° max error | ~0.004° |
| 10 Hz | 0.40° max error | ~0.04° |
| 50 Hz | 1.98° max error | ~0.20° |

> [!TIP]
> Interpolation is done entirely on the rotor side with just 2 stored values. No history buffer needed. The stator is completely unaware of this — it just streams encoder positions.

### Issue 3: Stator TX Queue Priority

Commands should NOT be delayed by encoder updates. Simple priority scheme:

```cpp
// Stator TX: check command queue first, then encoder queue
if (!rs485_tx_busy()) {
    if (cmd_queue_has_items()) {
        send(cmd_queue_pop());     // Commands first
    } else if (enc_queue_has_items()) {
        send(enc_queue_pop());     // Then encoder updates
    }
}
```

### Issue 4: What If Encoder Timer Fires During DMA TX?

The repeating timer callback fires every 100µs regardless of DMA state:

```cpp
bool encoder_timer_callback(repeating_timer* t) {
    int32_t enc = getRealEncoder();
    
    // Build packet in a staging area
    EncUpdatePacket pkt;
    pkt.sync = RS485_SYNC;
    pkt.type = RS485_TYPE_ENC;
    pkt.encoder = enc;
    pkt.seq = enc_seq++;
    pkt.crc = crc32(...);
    
    // Push to queue (non-blocking, ~50ns)
    if (!enc_tx_queue_push(&pkt)) {
        // Queue full — skip this update (will send next one in 100µs)
    }
    return true;
}
```

The timer never touches DMA directly — it only pushes to a queue. The main loop drains the queue. This is safe even if the timer fires while DMA is active.

### Issue 5: Rotor Main Loop Timing Budget at 38.4k SPS

```
Budget per loop iteration: ~26µs (must complete before next ADC sample)

Breakdown:
  watchdog_update()           :   1µs
  ads.update()                :  10-50µs (includes SPI read + callback)
    └ onDataReady() callback  :   2µs (build packet + queue push)
  TX queue drain              :   1µs (DMA config, non-blocking)
  RS485 RX parser             :   5µs (parse 1-2 encoder packets)
  Status check                :   1µs
  ─────────────────────────────────
  Total:                        ~20-60µs
```

> [!WARNING]
> At 38.4k SPS (26µs interval), `ads.update()` can take up to 50µs, which already exceeds the interval! This means the loop can't keep up 1:1 — but that's OK because the ADS1263 buffers samples internally. The `update()` function will read and dispatch multiple pending samples in a single call if they've accumulated.

> The TX queue absorbs the burst. Queue depth of 16 can hold ~416µs of backlog, which is enough for occasional loop stalls.

---

## Final Architecture Diagram

```
┌──────────────────────────────────────────────────────────────────┐
│ ROTOR                                                            │
│                                                                  │
│  ┌─────────┐    onDataReady()    ┌──────────┐   DMA TX          │
│  │ ADS1263 ├────────────────────►│ TX Queue ├──────────►RS485 TX│
│  │  (SPI)  │    {adc, enc,      │ (16 slots)│  18B/pkt         │
│  └─────────┘     flags}          └──────────┘                    │
│                    ↑                    ↑                         │
│                    │ interpolated       │ status/ACK              │
│              ┌─────┴─────┐       ┌─────┴─────┐                  │
│              │  Encoder  │       │  Command  │                  │
│              │  Cache    │       │  Handler  │                  │
│              │ (2 values │       │           │                  │
│              │  + interp)│       └───────────┘                  │
│              └─────┬─────┘             ↑                         │
│                    │                   │                          │
│              RS485 RX Parser    ◄──────┘                         │
│              (sync+CRC)                                          │
│                    ↑                                              │
│  RS485 RX ◄── DMA RX ring buf                                   │
└──────────────────────────────────────────────────────────────────┘
                    ▲                              │
                    │ ENC_UPDATE (11B, 10kHz)       │ FusedSample (18B, per ADC)
                    │ COMMAND (13B, on-demand)      │ ACK (9B), STATUS (19B)
                    │                              ▼
┌──────────────────────────────────────────────────────────────────┐
│ STATOR (Core 0)                                                  │
│                                                                  │
│  ┌───────────┐  100µs timer   ┌──────────┐   DMA TX             │
│  │PIO Encoder├───────────────►│ TX Queue ├──────────►RS485 TX  │
│  └───────────┘  ENC_UPDATE    │(8 slots) │                      │
│                                │ +commands│                      │
│  ┌───────────┐                └──────────┘                      │
│  │ TCP RX    ├─► Route: local? → SharedState                    │
│  │ (TLV)    │         remote? → TX Queue                        │
│  └───────────┘                                                   │
│                                                                  │
│  RS485 RX Parser ──► FusedSample → TCP Queue → TCP TX           │
│                  ──► ACK → log                                   │
│                  ──► STATUS → store, include in heartbeat        │
│                                                                  │
│  TCP TX: TLV frames [MAGIC][LEN][TYPE][SEQ][payload][CRC]       │
│  TCP TX: Heartbeat/Status every 1s                               │
│  TCP TX: EncoderUpdate every 50ms (fallback when no ADC stream)  │
│                                                                  │
│ STATOR (Core 1)                                                  │
│  SharedState → Motor (FastAccelStepper)                          │
│              → Servo / Pulse / Alarm GPIO                        │
│              → NeoPixel LEDs                                     │
└──────────────────────────────────────────────────────────────────┘
```
