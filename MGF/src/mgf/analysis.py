"""
Analysis Engine for MGF Radar V2.
Provides FFT/Order analysis, envelope analysis (Hilbert), bearing defect
frequency calculator, TIR, and automatic peak detection with order labels.
"""

import numpy as np
from dataclasses import dataclass, field


@dataclass
class FFTPeak:
    """A detected peak in the FFT spectrum."""
    order: float
    magnitude: float
    label: str = ""   # e.g. "1X", "2X", "BPFO"


@dataclass
class BearingDefectFreqs:
    """Standard bearing defect frequencies as multiples of shaft speed."""
    bpfo: float = 0.0   # Ball Pass Frequency Outer
    bpfi: float = 0.0   # Ball Pass Frequency Inner
    bsf: float = 0.0    # Ball Spin Frequency
    ftf: float = 0.0    # Fundamental Train Frequency


class Analyzer:
    """Signal analysis toolkit for rotating machinery diagnostics."""

    def __init__(self):
        # Persistent Hanning windows (avoid re-allocation)
        self._window_cache: dict[int, np.ndarray] = {}

    def _get_window(self, n: int) -> np.ndarray:
        """Return a cached Hanning window of length n."""
        if n not in self._window_cache:
            self._window_cache[n] = np.hanning(n).astype(np.float32)
        return self._window_cache[n]

    # ------------------------------------------------------------------
    # FFT / Order Analysis
    # ------------------------------------------------------------------

    def perform_fft(self, adc_data: np.ndarray, sample_rate: float,
                    motor_speed_hz: float) -> tuple[np.ndarray, np.ndarray]:
        """
        Compute Order-domain FFT.

        Returns (orders, magnitudes) where orders = frequency / motor_speed.
        Magnitudes are RMS-scaled.
        """
        if len(adc_data) < 1024 or motor_speed_hz <= 0.01:
            return np.array([], dtype=np.float32), np.array([], dtype=np.float32)

        data = adc_data.astype(np.float32)

        # Remove DC offset
        data -= np.mean(data)

        # Apply Hanning window
        window = self._get_window(len(data))
        data *= window

        # Compute FFT
        fft_result = np.abs(np.fft.rfft(data))
        freqs = np.fft.rfftfreq(len(data), d=1.0 / sample_rate)

        # Convert to orders (multiples of running speed)
        orders = freqs / motor_speed_hz

        # Normalize to RMS magnitude
        mag = (fft_result / len(data)) * 2.0

        # Floor at epsilon for log-safe plotting
        np.clip(mag, 1e-9, None, out=mag)

        return orders.astype(np.float32), mag.astype(np.float32)

    # ------------------------------------------------------------------
    # Peak Detection
    # ------------------------------------------------------------------

    def detect_peaks(self, orders: np.ndarray, mag: np.ndarray,
                     threshold_db: float = -40.0,
                     max_peaks: int = 10,
                     min_order: float = 0.5,
                     max_order: float = 30.0,
                     bearing: BearingDefectFreqs | None = None
                     ) -> list[FFTPeak]:
        """
        Detect spectral peaks and label them as harmonic orders or bearing defects.

        Parameters
        ----------
        orders : array of order values
        mag : array of magnitudes (linear)
        threshold_db : minimum dB above noise floor to consider a peak
        max_peaks : maximum number of peaks to return
        min_order, max_order : search range
        bearing : optional bearing defect frequencies to label

        Returns
        -------
        List of FFTPeak sorted by magnitude (descending).
        """
        if len(orders) < 16 or len(mag) < 16:
            return []

        # Limit to search range
        mask = (orders >= min_order) & (orders <= max_order)
        if not np.any(mask):
            return []

        idx = np.where(mask)[0]
        m = mag[idx]
        o = orders[idx]

        # Noise floor estimate (median of magnitudes)
        noise_floor = np.median(m)
        threshold_linear = noise_floor * (10.0 ** (threshold_db / 20.0))
        if threshold_linear < 1e-9:
            threshold_linear = 1e-9

        # Simple local-max peak finder
        peaks: list[FFTPeak] = []
        for i in range(1, len(m) - 1):
            if m[i] > m[i - 1] and m[i] > m[i + 1] and m[i] > threshold_linear:
                peaks.append(FFTPeak(order=float(o[i]), magnitude=float(m[i])))

        # Sort by magnitude descending
        peaks.sort(key=lambda p: p.magnitude, reverse=True)
        peaks = peaks[:max_peaks]

        # Label peaks
        for p in peaks:
            p.label = self._label_peak(p.order, bearing)

        return peaks

    def _label_peak(self, order: float,
                    bearing: BearingDefectFreqs | None) -> str:
        """Assign a human-readable label to a peak based on its order."""

        # Check integer harmonics (1X, 2X, 3X ...)
        for n in range(1, 13):
            if abs(order - n) < 0.08:
                return f"{n}X"
            # Sub-harmonics
            if abs(order - n * 0.5) < 0.06 and n <= 4:
                return f"{n}/2X"

        # Check bearing defect frequencies
        if bearing:
            tol = 0.12
            for freq_val, label in [
                (bearing.bpfo, "BPFO"),
                (bearing.bpfi, "BPFI"),
                (bearing.bsf, "BSF"),
                (bearing.ftf, "FTF"),
            ]:
                if freq_val > 0.1:
                    # Check fundamental and first two harmonics
                    for mult in range(1, 4):
                        if abs(order - freq_val * mult) < tol:
                            prefix = f"{mult}×" if mult > 1 else ""
                            return f"{prefix}{label}"

        return ""

    # ------------------------------------------------------------------
    # Bearing Defect Frequency Calculator
    # ------------------------------------------------------------------

    @staticmethod
    def calculate_bearing_frequencies(
            num_balls: int,
            ball_diameter: float,
            pitch_diameter: float,
            contact_angle_deg: float = 0.0
    ) -> BearingDefectFreqs:
        """
        Calculate bearing defect frequencies as orders of shaft speed.

        Parameters
        ----------
        num_balls : number of rolling elements
        ball_diameter : diameter of rolling element (any unit)
        pitch_diameter : pitch circle diameter (same unit as ball_diameter)
        contact_angle_deg : contact angle in degrees (0 for radial bearings)

        Returns
        -------
        BearingDefectFreqs with all values in orders (multiples of shaft speed).
        """
        if pitch_diameter <= 0 or num_balls <= 0:
            return BearingDefectFreqs()

        cos_a = np.cos(np.radians(contact_angle_deg))
        ratio = ball_diameter / pitch_diameter

        ftf = 0.5 * (1.0 - ratio * cos_a)
        bpfo = (num_balls / 2.0) * (1.0 - ratio * cos_a)
        bpfi = (num_balls / 2.0) * (1.0 + ratio * cos_a)
        bsf = (pitch_diameter / (2.0 * ball_diameter)) * (
                1.0 - (ratio * cos_a) ** 2)

        return BearingDefectFreqs(
            bpfo=round(bpfo, 4),
            bpfi=round(bpfi, 4),
            bsf=round(bsf, 4),
            ftf=round(ftf, 4)
        )

    # ------------------------------------------------------------------
    # Envelope Analysis (Hilbert Transform)
    # ------------------------------------------------------------------

    @staticmethod
    def envelope_analysis(adc_data: np.ndarray,
                          sample_rate: float,
                          motor_speed_hz: float,
                          bandpass_low_order: float = 5.0,
                          bandpass_high_order: float = 50.0
                          ) -> tuple[np.ndarray, np.ndarray]:
        """
        Compute envelope spectrum via Hilbert transform for bearing diagnostics.

        Steps:
        1. Bandpass filter the raw signal (in frequency domain)
        2. Compute analytic signal via FFT-based Hilbert
        3. Extract envelope (magnitude of analytic signal)
        4. FFT of envelope → envelope spectrum

        Returns (orders, envelope_magnitude).
        """
        n = len(adc_data)
        if n < 1024 or motor_speed_hz <= 0.01:
            return np.array([], dtype=np.float32), np.array([], dtype=np.float32)

        data = adc_data.astype(np.float64)
        data -= np.mean(data)

        # FFT of raw signal
        F = np.fft.fft(data)
        freqs = np.fft.fftfreq(n, d=1.0 / sample_rate)

        # Bandpass filter
        low_hz = bandpass_low_order * motor_speed_hz
        high_hz = bandpass_high_order * motor_speed_hz
        mask = (np.abs(freqs) < low_hz) | (np.abs(freqs) > high_hz)
        F[mask] = 0.0

        # Hilbert transform → analytic signal
        h = np.zeros(n)
        if n % 2 == 0:
            h[0] = h[n // 2] = 1.0
            h[1:n // 2] = 2.0
        else:
            h[0] = 1.0
            h[1:(n + 1) // 2] = 2.0

        analytic = np.fft.ifft(F * h)
        envelope = np.abs(analytic)

        # Remove DC from envelope
        envelope -= np.mean(envelope)

        # FFT of envelope
        env_fft = np.abs(np.fft.rfft(envelope))
        env_freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)

        # Convert to orders
        orders = env_freqs / motor_speed_hz
        mag = (env_fft / n) * 2.0
        np.clip(mag, 1e-9, None, out=mag)

        return orders.astype(np.float32), mag.astype(np.float32)

    # ------------------------------------------------------------------
    # TIR (Total Indicator Reading)
    # ------------------------------------------------------------------

    @staticmethod
    def calculate_tir(polar_bins: np.ndarray
                      ) -> tuple[float, float, float]:
        """
        Calculate Total Indicator Reading from a 360-degree polar scan.

        Returns (max_val, min_val, tir).
        """
        mask = polar_bins != 0.0
        valid = polar_bins[mask]

        if len(valid) < 10:
            return 0.0, 0.0, 0.0

        max_val = float(np.max(valid))
        min_val = float(np.min(valid))
        tir = max_val - min_val

        return max_val, min_val, tir

    # ------------------------------------------------------------------
    # Run-out (peak-to-peak per revolution)
    # ------------------------------------------------------------------

    @staticmethod
    def calculate_runout(polar_bins: np.ndarray
                         ) -> tuple[float, float, float]:
        """
        Calculate run-out from polar data.

        Returns (high_spot_deg, low_spot_deg, runout_pk_pk).
        """
        mask = polar_bins != 0.0
        valid_idx = np.where(mask)[0]

        if len(valid_idx) < 10:
            return 0.0, 0.0, 0.0

        valid = polar_bins[valid_idx]
        high_idx = valid_idx[np.argmax(valid)]
        low_idx = valid_idx[np.argmin(valid)]

        return float(high_idx), float(low_idx), float(np.max(valid) - np.min(valid))
