# MGF Radar V2 - Actionable To-Do List

## 🔴 High Priority

- [ ] **Hardware Testing:** Perform physical validation of the new full-duplex RS485 communication link between the Rotor and Stator.
- [ ] **Data Validation:** Confirm that the fusion of ADC samples with encoder positions at 38.4k SPS works flawlessly without dropping packets or freezing.

## 🟡 Medium Priority

- [ ] **GUI Refinement:** Polish the PySide6/VisPy user interface based on user feedback.
- [ ] **Analysis Features:** Test the envelope analysis (Hilbert transform) with real bearing vibration data to confirm accurate order calculations.

## 🟢 Low Priority

- [ ] **Documentation:** Update any schematic diagrams to reflect the full-duplex RS485 wiring changes.
- [ ] **Packaging:** Create a standalone executable for the Python GUI application.

---
*Note: All V1 related migration tasks and performance bottlenecks (e.g. `findEncoderAtTime` interpolation, sliding window TCP parser, VisPy circular buffer updates) have been successfully completed and archived.*