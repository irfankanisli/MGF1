# MGF Radar V2

This repository implements a **distributed, high-speed data acquisition and order analysis system**—referred to as "MGF Radar V2". It is designed to capture highly precise analog measurements from a rotating system while tracking its exact angular position, allowing for real-time polar (radar) plotting, vibration/order analysis, and bearing diagnostics.

The system is built on a 3-tier architecture with rotor-side data fusion and high-throughput DMA communication.

## System Architecture

```
┌───────────────────────────────────────┐
│              HOST PC                  │
│       Python (PySide6 / VisPy)        │
└───────────▲───────────────┬───────────┘
            │ TCP       TCP │ Commands
            │ Telemetry     ▼
┌───────────┴───────────────┴───────────┐
│             STATOR                    │
│    RP2040 Gateway (Core 0 & 1)        │
└───────────▲───────────────┬───────────┘
            │ RS485 (Fused) │ RS485 (Encoder stream @ 10 kHz)
            │ 8 Mbps        ▼
┌───────────┴───────────────┴───────────┐
│              ROTOR                    │
│    RP2040 Sensor Node (ADS1263)       │
└───────────────────────────────────────┘
```

### 1. Host Application (`src/radarMGF.py`)
A desktop GUI application written in Python using `PySide6`, `pyqtgraph`, and `VisPy`.
- **Automatic Discovery:** Automatically discovers the stator gateway on the local network via mDNS (`mgf-stator.local`) and fallback UDP broadcast, automatically establishing a TCP connection.
- **Connection Management:** Features automatic reconnect with exponential backoff and heartbeat monitoring.
- **High-Performance TCP Parser:** Uses a zero-copy index-based TCP parser (via memoryview sliding window) to prevent memory allocation and GC overhead under high-rate streaming.
- **Data Engine:** Maintains pre-allocated NumPy ring buffers, supports recording data sessions into compressed `.mgf` files, and includes a full playback/replay engine.
- **Visualization:** Real-time **Polar "Radar" View** (Voltage/Distance vs Angle), **Waterfall Spectrogram** (optimized with circular index rendering), and **Order Analysis (FFT) View**.
- **Advanced Diagnostics:** stand-alone **Envelope Analysis** (via Hilbert transform) for bearing diagnostics, automatic FFT **peak detection** with 1X/2X harmonics labeling, and a **bearing defect frequency calculator** (BPFO, BPFI, BSF, FTF).
- **Settings Persistence:** Automatic JSON-based loading and saving of network, motor, and ADC settings in `settings.json`.

### 2. "Stator" Gateway (`src/stator.cpp`)
An optimized dual-core controller running on a Raspberry Pi Pico (RP2040) using the Arduino core.
- **Core 0 (Comms & Routing):**
  - Manages a W5500 Ethernet controller, running a custom DHCP server and TCP server.
  - Reads a high-speed quadrature encoder using the RP2040's **PIO (Programmable I/O)** state machines.
  - Streams encoder updates to the Rotor over RS485 at 10 kHz.
  - Forwards fused data packets received from the Rotor to the TCP stream.
- **Core 1 (Motor Control & I/O):**
  - Uses `FastAccelStepper` to drive the main stepper motor.
  - Controls NeoPixel status LEDs, servo positioning, and pulse/alarm clearing inputs.

### 3. "Rotor" Sensor Node (`src/rotor.cpp`)
A remote sensor node rotating on the rotor mechanism, also running on an RP2040.
- **High-Speed ADC:** Communicates with a high-precision **ADS1263** 32-bit ADC via SPI.
- **Rotor-Side Fusion:** Continuously receives encoder positions from the Stator and caches the latest one. When the ADC fires `DRDY`, it binds the current ADC sample to the latest cached encoder angle, ensuring microsecond-accurate data alignment.
- **Binary RS485 Streaming:** Transmits fused data blocks back to the Stator over an **8 Mbps full-duplex RS485 link** using DMA.

---

## Communication Protocol V2

The RS485 link uses a lightweight fixed-size framing protocol instead of COBS, maximizing link throughput and reducing processor overhead:

```
┌──────────┬──────┬────────────────────┬──────────┐
│  SYNC    │ TYPE │     PAYLOAD        │   CRC32  │
│  0xAA55  │ 1B   │  (fixed per type)  │   4B     │
│  2 bytes │      │                    │          │
└──────────┴──────┴────────────────────┴──────────┘
```

- **ENC_UPDATE (13B):** Stator streams encoder positions to Rotor at 10 kHz.
- **FUSED_SAMPLE (18B):** Rotor streams fused `{adc, encoder}` to Stator at up to 38,400 SPS (utilizes ~69% of the 8 Mbps link).
- **COMMAND (13B):** Host commands (TCP) passed through to Rotor.
- **ACK (9B) / STATUS (18B):** Handshake and telemetry packets.

TCP communication wraps the payload in a TLV header containing a magic word (`0xA55A`), type, sequence, and a trailing CRC32 checksum.
