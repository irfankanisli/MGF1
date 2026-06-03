import numpy as np
import threading
import queue
import time
from . import protocol
from .session import save_session

class DataEngine:
    def __init__(self, max_points=1000000):
        self.max_points = max_points
        self.lock = threading.Lock()
        
        # Ring buffers for fast plotting
        self.adc_data = np.zeros(max_points, dtype=np.float32)
        self.enc_data = np.zeros(max_points, dtype=np.float32)
        self.head = 0
        self.tail = 0
        self.count = 0
        
        # State from status/hello
        self.rotor_online = False
        self.motor_speed = 0.0
        self.encoder_ppr = 3600
        self.total_samples_received = 0
        self.current_adc_config = None
        
        # Sweepline pos
        self.current_angle_deg = 0.0
        self.current_data_mode = 1 # 1 = Voltage, 0 = RAW
        
        # Polar plot binning (360 degrees)
        self.polar_bins = np.zeros(360, dtype=np.float32)
        self.polar_counts = np.zeros(360, dtype=np.int32)
        
        # Recording (CSV + .mgf session)
        self.recording = False
        self.record_file = None
        self.csv_writer = None
        self.recording_adc = []
        self.recording_enc = []
        
        # Replay Mode State
        self.replay_mode = False
        self.replay_adc = None
        self.replay_enc = None
        self.replay_idx = 0
        self.replay_rate_sps = 2400.0
        
        # Coil alignment phase offset (degrees)
        self.phase_offset_deg = 0.0
        
        # Min/Max tracking (None indicates uninitialized)
        self.min_voltage = None
        self.max_voltage = None
        self.min_raw = None
        self.max_raw = None
        self.last_raw = 0
        self.last_voltage = 0.0
        
    def reset_min_max(self):
        with self.lock:
            self.min_voltage = None
            self.max_voltage = None
            self.min_raw = None
            self.max_raw = None
            
    def clear_active_buffers(self):
        """Reset circular buffers and polar bins."""
        self.head = 0
        self.tail = 0
        self.count = 0
        self.total_samples_received = 0
        self.adc_data.fill(0.0)
        self.enc_data.fill(0.0)
        self.polar_bins.fill(0.0)
        self.polar_counts.fill(0)
        self.current_angle_deg = 0.0
        
    def start_recording(self):
        import csv
        from datetime import datetime
        with self.lock:
            if not self.recording:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                self.record_file = open(f"radar_data_{ts}.csv", 'w', newline='')
                self.csv_writer = csv.writer(self.record_file)
                self.csv_writer.writerow(['EncoderDeg', 'Value', 'Status', 'DataType'])
                self.recording_adc = []
                self.recording_enc = []
                self.recording = True
                
    def stop_recording(self, filepath=None):
        """Stop recording and save session data to .mgf file."""
        with self.lock:
            if self.recording:
                self.recording = False
                if self.record_file:
                    self.record_file.close()
                    self.record_file = None
                
                # Save as .mgf if we have collected data
                if len(self.recording_adc) > 0:
                    adc_arr = np.array(self.recording_adc, dtype=np.float32)
                    enc_arr = np.array(self.recording_enc, dtype=np.float32)
                    
                    if not filepath:
                        from datetime import datetime
                        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                        filepath = f"radar_session_{ts}.mgf"
                        
                    save_session(
                        filepath,
                        adc_arr,
                        enc_arr,
                        rate_sps=self.replay_rate_sps, # Guess or use current configuration
                        motor_speed_hz=self.motor_speed,
                        data_mode=self.current_data_mode
                    )
                self.recording_adc = []
                self.recording_enc = []

    def add_fused_sample(self, adc_val, enc_val, status, data_type, flags=0):
        # Convert encoder to degrees
        deg = (enc_val % self.encoder_ppr) / self.encoder_ppr * 360.0
        # Apply alignment phase offset
        deg = (deg - self.phase_offset_deg) % 360.0
        
        # Parse data
        if data_type == 1:
            import struct
            val = struct.unpack('<f', struct.pack('<i', adc_val))[0]
        else:
            val = float(adc_val)
            
        with self.lock:
            self.current_data_mode = data_type
            
            # Min/Max tracking
            if data_type == 1:
                self.last_voltage = val
                if self.min_voltage is None or val < self.min_voltage: self.min_voltage = val
                if self.max_voltage is None or val > self.max_voltage: self.max_voltage = val
            else:
                self.last_raw = adc_val
                if self.min_raw is None or adc_val < self.min_raw: self.min_raw = adc_val
                if self.max_raw is None or adc_val > self.max_raw: self.max_raw = adc_val

            self.adc_data[self.head] = val
            self.enc_data[self.head] = deg
            self.current_angle_deg = deg
            
            self.total_samples_received += 1

            # Update polar bins (overwrite to show real-time sweep instead of infinite average)
            bin_idx = int(deg) % 360
            self.polar_bins[bin_idx] = val
            self.polar_counts[bin_idx] = 1
            
            if self.recording:
                self.recording_adc.append(val)
                self.recording_enc.append(deg)
                if self.csv_writer:
                    self.csv_writer.writerow([deg, val, status, data_type])
            
            self.head = (self.head + 1) % self.max_points
            if self.count < self.max_points:
                self.count += 1
            else:
                self.tail = (self.tail + 1) % self.max_points

    def process_queue(self, rx_queue: queue.Queue):
        if self.replay_mode:
            # In replay mode, do not process live packets
            return
            
        try:
            while True:
                pkt_type, payload = rx_queue.get_nowait()
                
                if pkt_type == protocol.TCP_TYPE_FUSED_SAMPLE:
                    adc_val, enc_val, adc_status, data_type, flags = protocol.STRUCT_FUSED_SAMPLE.unpack(payload)
                    self.add_fused_sample(adc_val, enc_val, adc_status, data_type, flags)
                    
                elif pkt_type == protocol.TCP_TYPE_ENC_UPDATE:
                    timestamp, enc_val = protocol.STRUCT_ENC_UPDATE.unpack(payload)
                    raw_deg = (enc_val % self.encoder_ppr) / self.encoder_ppr * 360.0
                    self.current_angle_deg = (raw_deg - self.phase_offset_deg) % 360.0
                    
                elif pkt_type == protocol.TCP_TYPE_STATUS:
                    up, spd, enc, ppr, r_on, r_err, ro_err, q_depth = protocol.STRUCT_STATUS.unpack(payload)
                    self.motor_speed = spd
                    self.encoder_ppr = ppr
                    self.rotor_online = (r_on != 0)
                    
                elif pkt_type == protocol.TCP_TYPE_HELLO_ACK:
                    parts = protocol.STRUCT_HELLO_ACK.unpack(payload)
                    self.encoder_ppr = parts[2]
                    self.motor_speed = parts[3]
                    self.current_adc_config = parts[4:]
                    
                elif pkt_type == protocol.TCP_TYPE_ADC_CONFIG:
                    self.current_adc_config = protocol.STRUCT_ADC_CONFIG.unpack(payload)
                    
        except queue.Empty:
            pass

    def get_latest_data(self, num_points):
        with self.lock:
            if self.count == 0:
                return np.array([]), np.array([])
                
            n = min(num_points, self.count)
            start = (self.head - n) % self.max_points
            
            if start < self.head:
                adc = self.adc_data[start:self.head]
                enc = self.enc_data[start:self.head]
            else:
                adc = np.concatenate((self.adc_data[start:], self.adc_data[:self.head]))
                enc = np.concatenate((self.enc_data[start:], self.enc_data[:self.head]))
                
            return enc, adc
            
    def get_polar_data(self):
        with self.lock:
            return self.polar_bins.copy()

    # ==========================================
    # REPLAY MODE METHODS
    # ==========================================
    def load_for_replay(self, adc, enc, rate_sps, motor_speed_hz, data_mode):
        with self.lock:
            self.replay_adc = adc
            self.replay_enc = enc
            self.replay_rate_sps = rate_sps
            self.motor_speed = motor_speed_hz
            self.current_data_mode = data_mode
            self.replay_idx = 0
            self.replay_mode = True
            self.phase_offset_deg = 0.0
            
        self.clear_active_buffers()
        self.reset_min_max()
        
    def stop_replay(self):
        with self.lock:
            self.replay_mode = False
            self.replay_adc = None
            self.replay_enc = None
            self.replay_idx = 0
        self.clear_active_buffers()
        self.reset_min_max()
        
    def seek_replay(self, idx):
        """Scrub to a specific sample index in replay mode."""
        with self.lock:
            if self.replay_adc is None:
                return
            idx = max(0, min(idx, len(self.replay_adc)))
            self.replay_idx = idx
            
        self.clear_active_buffers()
        self.reset_min_max()
        
        # Populate history buffer up to the current index
        start_idx = max(0, idx - self.max_points)
        for i in range(start_idx, idx):
            val = self.replay_adc[i]
            deg = self.replay_enc[i]
            
            # Reconstruct dummy raw or voltage values based on data mode
            self.adc_data[self.head] = val
            self.enc_data[self.head] = deg
            self.current_angle_deg = deg
            
            if self.current_data_mode == 1:
                self.last_voltage = val
                if self.min_voltage is None or val < self.min_voltage: self.min_voltage = val
                if self.max_voltage is None or val > self.max_voltage: self.max_voltage = val
            else:
                self.last_raw = int(val)
                if self.min_raw is None or val < self.min_raw: self.min_raw = int(val)
                if self.max_raw is None or val > self.max_raw: self.max_raw = int(val)
                
            bin_idx = int(deg) % 360
            self.polar_bins[bin_idx] = val
            self.polar_counts[bin_idx] = 1
            
            self.head = (self.head + 1) % self.max_points
            if self.count < self.max_points:
                self.count += 1
            else:
                self.tail = (self.tail + 1) % self.max_points

    def step_replay(self, count):
        """Step forward by 'count' samples."""
        with self.lock:
            if self.replay_adc is None:
                return 0
            
            total_samples = len(self.replay_adc)
            if self.replay_idx >= total_samples:
                return 0
                
            end_idx = min(self.replay_idx + count, total_samples)
            actual_count = end_idx - self.replay_idx
            
            for i in range(self.replay_idx, end_idx):
                val = self.replay_adc[i]
                deg = self.replay_enc[i]
                
                self.adc_data[self.head] = val
                self.enc_data[self.head] = deg
                self.current_angle_deg = deg
                
                if self.current_data_mode == 1:
                    self.last_voltage = val
                    if self.min_voltage is None or val < self.min_voltage: self.min_voltage = val
                    if self.max_voltage is None or val > self.max_voltage: self.max_voltage = val
                else:
                    self.last_raw = int(val)
                    if self.min_raw is None or val < self.min_raw: self.min_raw = int(val)
                    if self.max_raw is None or val > self.max_raw: self.max_raw = int(val)
                    
                bin_idx = int(deg) % 360
                self.polar_bins[bin_idx] = val
                self.polar_counts[bin_idx] = 1
                
                self.head = (self.head + 1) % self.max_points
                if self.count < self.max_points:
                    self.count += 1
                else:
                    self.tail = (self.tail + 1) % self.max_points
                    
            self.replay_idx = end_idx
            return actual_count
