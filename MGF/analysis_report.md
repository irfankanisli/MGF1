# MGF Radar V2 — Codebase Overhaul & Performance Audit Report

## 1. Architectural Evolution

The MGF Radar V2 codebase has undergone a complete architectural redesign, addressing critical performance bottlenecks, race conditions, and synchronization issues identified in the original implementation.

### From V1 (Stator-Side Interpolation) to V2 (Rotor-Side Fusion)
*   **V1 Design:** Stator captured encoder positions and buffered them in a historical circular log. Rotor took ADC samples and streamed them over RS485. Stator had to perform a lookup (`findEncoderAtTime`) using estimated transmission delays to pair samples.
    *   *Drawback:* Jitter in the RS485 link caused temporal misalignment. Linear searches in core interrupt handlers introduced stepper motor speed jitter.
*   **V2 Design (Rotor-Side Fusion):** Stator streams encoder positions to the Rotor at 10 kHz. The Rotor maintains the latest encoder position in a local cache. When the ADC fires `DRDY`, the Rotor binds the ADC sample to the current encoder position and streams the pre-fused packet back.
    *   *Advantage:* Zero jitter, perfect microsecond-level synchronization, and stator/rotor code complexity is drastically reduced.

---

## 2. Core Overhaul Components & Fixes Applied

### A. Static Assert & Build Issues Resolved
*   **Struct Padding:** Fixed incorrect size assumptions in `static_assert` statements inside `mgf_protocol.h`. Packets under `#pragma pack(push, 1)` were asserted to be 11 and 17 bytes but were actually 13 and 18 bytes.
*   **Stepper Motor Constants:** Added missing `#define MOTOR_STEPS_PER_REV` in `stator.cpp` to prevent compile errors.
*   **DHCP Leases:** Corrected DHCP server boot-up bug by zero-initializing the `_leases` array to avoid loading random memory.

### B. High-Speed RS485 Comms Overhaul
*   **Framing:** Replaced processor-heavy COBS (Consistent Overhead Byte Stuffing) framing with fixed-size packets led by a unique sync word (`0xAA55`) and validated by a fast CRC32 checksum.
*   **DMA Transfer:** Leveraged RP2040 DMA to read RS485 data into a ring buffer without byte-by-byte CPU interrupts.

### C. Host Application Optimizations (Python/PySide6)
*   **Sliding-Window TCP Parser:** Rewrote the TCP parsing mechanism in `connection.py` using a memoryview-based sliding window. Instead of deleting processed bytes (`del buffer[:total_len]`), which causes $O(N)$ memory copies, the new parser uses a read pointer and shifts leftover data only when compacting, reducing CPU spikes to near zero.
*   **Waterfall Plot Circular Buffer:** Optimized `plot_waterfall.py` to use a circular write index with a pre-allocated display buffer. This eliminates the overhead of calling `np.roll()` and allocating new numpy arrays every frame, avoiding GUI stutters and Garbage Collector overhead.
*   **Autodiscovery & Heartbeat:** Fully integrated mDNS (`mgf-stator.local`) and UDP broadcast into the discovery sequence. Heartbeat packets are exchanged every 2 seconds with automatic reconnection on drops.

---

## 3. High-Fidelity Diagnostic Capabilities

The analytical engine in `analysis.py` has been updated with industrial-grade algorithms:
1.  **Envelope Analysis (Hilbert Transform):** A full analytic signal generation technique that filters raw high-frequency carrier waves, extracts the amplitude envelope, and computes the envelope spectrum to identify sub-harmonic bearing defect frequencies.
2.  **Bearing Defect Frequency Calculator:** Converts mechanical dimensions (pitch diameter, ball diameter, ball count, contact angle) into BPFO, BPFI, BSF, and FTF order-multiples.
3.  **FFT Peak Labeling:** Automatic peak detection labeling integer harmonics (1X, 2X, nX) and matching bearing defect indicators dynamically.