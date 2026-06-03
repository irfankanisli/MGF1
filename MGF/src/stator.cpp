/**
 * @file stator.cpp
 * @brief MGF Stator - Dual Core (Multicore) Implementation - V2 Protocol
 * Core 0: Ethernet, RS485, Protocol V2
 * Core 1: Motor, LEDs, GPIO
 */

#include <Adafruit_NeoPixel.h>
#include <Arduino.h>
#include <EthernetUdp.h>
#include <Ethernet_Generic.h>
#include <MDNS_Generic.h>
#include <SPI.h>

#include "hardware/gpio.h"
#include "hardware/pio.h"
#include "hardware/uart.h"
#include "hardware/watchdog.h"
#include "pico/multicore.h"
#include "pico/stdlib.h"
#include "quadrature.pio.h"

#include "FastAccelStepper.h"
#include "crc.h"
#include "dhcp_server.h"
#include "mgf_protocol.h"
#include "rs485_dma.h"
#include "rs485_framing.h"
#include "spsc_queue.h"

// ===== CONFIGURATION =====
#define UART_HW uart1

// W5500 PINOUT
#define W5500_MISO_PIN 16
#define W5500_CS_PIN 17
#define W5500_SCK_PIN 18
#define W5500_MOSI_PIN 19
#define W5500_RST_PIN 20
#define W5500_INT_PIN 21

// RS485 PINOUT
#define RS485_TX_PIN 4
#define RS485_RX_PIN 5
#define RS485_CTRL_PIN 3
#define RS485_BAUD 8000000

// LED
#define LED_PIN 13
#define LED_COUNT 8
#define LED_BRIGHT 40
Adafruit_NeoPixel strip(LED_COUNT, LED_PIN, NEO_GRB + NEO_KHZ800);

// ===== SHARED STATE (Core 0 -> Core 1) =====
volatile float shared_motor_speed = 0.0;
volatile bool shared_servo_state = false;
volatile bool shared_pulse_clear_req = false;
volatile bool shared_alarm_reset_req = false;
volatile bool shared_ethernet_connected = false;

// LED Vars
uint32_t led_timer = 0;
bool led6_state = false;
uint8_t led_anim_phase = 0;
volatile uint32_t led_flash_timestamps[8] = {0};

// MOTOR & NETWORK
#define MOTOR_STEPS_PER_REV 200
#define MOTOR_STEP_PIN 8
#define MOTOR_DIR_PIN 9
#define SERVO_PIN 10
#define PULSE_CLEAR_PIN 11
#define ALARM_RESET_PIN 12
#define TCP_PORT 5000
#define UDP_DISCOVERY_PORT 5001

// ENCODER SETTINGS
#define QUADRATURE_A_PIN 6
#define QUADRATURE_B_PIN 7

volatile uint16_t current_enc_ppr = 3600;
volatile uint32_t shared_motor_accel = 3600;

PIO pio = pio0;
uint sm;
uint offset;
volatile int32_t encoder_offset = 0;
volatile uint16_t enc_seq = 0;

// Motor Engine (Core 1)
FastAccelStepperEngine engine;
FastAccelStepper *stepper = NULL;

// IP Settings
byte mac[] = {0xDE, 0xAD, 0xBE, 0xEF, 0xFE, 0xED};
IPAddress myIP(169, 254, 1, 177);
IPAddress subnet(255, 255, 0, 0);
IPAddress gateway(169, 254, 1, 1);

EthernetServer server(TCP_PORT);
EthernetClient client;
EthernetUDP udp;
EthernetUDP dhcpUdp;
DhcpServer dhcpServer;
EthernetUDP mdnsUdp;
MDNS mdns(mdnsUdp);

bool ethernet_online = false;
bool dhcp_server_active = false;
bool rotor_online = false;
uint32_t last_rotor_packet_time = 0;

// Cached ADC config (updated from rotor config reports)
TcpAdcConfig cached_adc_config = {
    MGF_DEFAULT_GAIN, MGF_DEFAULT_RATE, MGF_DEFAULT_PGA_BYPASS,
    MGF_DEFAULT_FILTER,
    MGF_DEFAULT_CHOP, MGF_DEFAULT_CONV_MODE, MGF_DEFAULT_CONV_DELAY, MGF_DEFAULT_REF_REVERSE,
    MGF_DEFAULT_INPUT_POS, MGF_DEFAULT_INPUT_NEG,
    MGF_DEFAULT_REF_POS, MGF_DEFAULT_REF_NEG,
    MGF_DEFAULT_VBIAS, MGF_DEFAULT_INTREF,
    MGF_DEFAULT_IDAC1_MAG, MGF_DEFAULT_IDAC2_MAG, MGF_DEFAULT_IDAC1_MUX, MGF_DEFAULT_IDAC2_MUX,
    MGF_DEFAULT_DATA_MODE
};

// ===== RS485 & DMA =====
#define RX_RING_SIZE 4096
__attribute__((aligned(RX_RING_SIZE))) uint8_t rs485_rx_buf[RX_RING_SIZE];

mgf::RS485DMA rs485;
mgf::RS485Parser parser(rs485_rx_buf, RX_RING_SIZE);

// TX Queues
struct TxItem {
  uint8_t data[24];
  size_t len;
};
mgf::SPSCQueue<TxItem, 16> enc_tx_queue;
mgf::SPSCQueue<TxItem, 8> cmd_tx_queue;

struct repeating_timer enc_timer;

// ===== TCP QUEUE =====
struct TcpBufferItem {
  uint8_t data[48]; // Max TLV packet size (HelloAck with config = ~41 bytes)
  size_t len;
};
mgf::SPSCQueue<TcpBufferItem, 1024> tcp_queue;

uint32_t tcp_queue_loss_count = 0;
uint16_t tcp_seq = 0;

// ===== TCP RX =====
#define TCP_RX_BUF_SIZE 2048
uint8_t tcp_rx_buf[TCP_RX_BUF_SIZE];
uint16_t tcp_rx_head = 0;
uint16_t tcp_rx_tail = 0;

// ===== PIO ENCODER =====
void init_pio_encoder() {
  offset = pio_add_program(pio, &quadratureA_program);
  sm = pio_claim_unused_sm(pio, true);
  gpio_init(QUADRATURE_A_PIN);
  gpio_init(QUADRATURE_B_PIN);
  gpio_set_dir(QUADRATURE_A_PIN, GPIO_IN);
  gpio_set_dir(QUADRATURE_B_PIN, GPIO_IN);
  quadratureA_program_init(pio, sm, offset, QUADRATURE_A_PIN, QUADRATURE_B_PIN);
  pio_sm_set_enabled(pio, sm, true);
}

int32_t getRawEncoderCounts() {
  pio_sm_exec_wait_blocking(pio, sm, pio_encode_in(pio_x, 32));
  return (int32_t)pio_sm_get_blocking(pio, sm);
}

int32_t getRealEncoder() {
  int32_t raw_val = getRawEncoderCounts();
  int32_t adjusted_val = (raw_val - encoder_offset) % current_enc_ppr;
  if (adjusted_val < 0)
    adjusted_val += current_enc_ppr;
  return adjusted_val;
}

// ===== ENCODER TIMER =====
bool enc_timer_callback(struct repeating_timer *t) {
  int32_t enc = getRealEncoder();
  static int32_t last_sent_enc = -1;

  if (enc == last_sent_enc) {
    return true;
  }
  last_sent_enc = enc;

  EncUpdatePacket pkt;
  pkt.sync = RS485_SYNC_WORD;
  pkt.type = RS485_TYPE_ENC_UPDATE;
  pkt.encoder = enc;
  pkt.seq = enc_seq++;
  pkt.crc = crc32(&pkt.type, sizeof(pkt) - 6);

  TxItem item;
  memcpy(item.data, &pkt, sizeof(pkt));
  item.len = sizeof(pkt);

  enc_tx_queue.push(item);
  return true;
}

// ===== TCP UTILS =====
void push_tcp_packet(uint8_t type, const void *payload, size_t payload_len) {
  if (!shared_ethernet_connected)
    return;

  TcpHeader hdr;
  hdr.magic = MGF_TCP_MAGIC;
  hdr.length = payload_len;
  hdr.type = type;
  hdr.sequence = tcp_seq++;

  TcpBufferItem item;
  item.len = sizeof(hdr) + payload_len + 4;

  memcpy(item.data, &hdr, sizeof(hdr));
  memcpy(item.data + sizeof(hdr), payload, payload_len);

  uint32_t c = crc32(item.data, sizeof(hdr) + payload_len);
  memcpy(item.data + sizeof(hdr) + payload_len, &c, 4);

  if (!tcp_queue.push(item)) {
    tcp_queue_loss_count++;
  }
}

// ===== RS485 PARSER CALLBACK =====
void on_rs485_packet(uint8_t type, const uint8_t *pkt, size_t len) {
  rotor_online = true;
  last_rotor_packet_time = millis();
  led_flash_timestamps[2] = millis(); // RX Flash

  if (type == RS485_TYPE_FUSED) {
    // [SYNC(2)] [TYPE(1)] [PAYLOAD(11)] [CRC(4)]
    TcpFusedSample tcp_payload;
    memcpy(&tcp_payload, &pkt[3], sizeof(TcpFusedSample));
    push_tcp_packet(TCP_TYPE_FUSED_SAMPLE, &tcp_payload,
                    sizeof(TcpFusedSample));

  } else if (type == RS485_TYPE_ACK) {
    AckPacketRS485 ack;
    memcpy(&ack.cmd_seq, &pkt[3], sizeof(AckPacketRS485) - 7);

    TcpAck tcp_payload;
    tcp_payload.cmd = ack.cmd_seq;
    tcp_payload.status = ack.status;
    push_tcp_packet(TCP_TYPE_ACK, &tcp_payload, sizeof(TcpAck));

  } else if (type == RS485_TYPE_CONFIG) {
    // Cache config and forward to host
    memcpy(&cached_adc_config, &pkt[3], sizeof(TcpAdcConfig));
    push_tcp_packet(TCP_TYPE_ADC_CONFIG, &cached_adc_config, sizeof(TcpAdcConfig));

  } else if (type == RS485_TYPE_STATUS) {
    // Status updates can be merged into host telemetry
  }
}

// ===== COMMAND ROUTING =====
bool handleHostCommand(const uint8_t *buffer, size_t len) {
  if (len < sizeof(TcpHeader) + 4)
    return false;

  TcpHeader *hdr = (TcpHeader *)buffer;
  if (hdr->magic != MGF_TCP_MAGIC)
    return false;

  uint32_t expected_crc = crc32(buffer, sizeof(TcpHeader) + hdr->length);
  uint32_t received_crc;
  memcpy(&received_crc, buffer + sizeof(TcpHeader) + hdr->length, 4);
  if (expected_crc != received_crc)
    return false;

  if (hdr->type == TCP_TYPE_HELLO) {
    TcpHelloAck ack = {0};
    ack.protocol_version = MGF_PROTOCOL_VERSION;
    ack.capabilities = 0;
    ack.encoder_ppr = current_enc_ppr;
    ack.motor_speed_hz = shared_motor_speed / MOTOR_STEPS_PER_REV;
    ack.adc_config = cached_adc_config;
    push_tcp_packet(TCP_TYPE_HELLO_ACK, &ack, sizeof(ack));
    return true;
  }

  if (hdr->type != TCP_TYPE_CMD)
    return true; // Unknown but valid packet with valid CRC

  TcpCmd cmd;
  memcpy(&cmd, buffer + sizeof(TcpHeader), sizeof(TcpCmd));

  switch (cmd.cmd) {
  case CMD_SET_MOTOR_SPEED:
    shared_motor_speed = CMD_PARAM_FLOAT(cmd.param_raw) * MOTOR_STEPS_PER_REV;
    break;
  case CMD_SET_SERVO:
    shared_servo_state = (cmd.param_raw & 0x01);
    break;
  case CMD_CLEAR_PULSE:
    shared_pulse_clear_req = true;
    encoder_offset = getRawEncoderCounts();
    break;
  case CMD_RESET_ALARM:
    shared_alarm_reset_req = true;
    break;
  case CMD_SET_ENCODER_PPR:
    current_enc_ppr = (uint16_t)(cmd.param_raw & 0xFFFF);
    break;
  case CMD_SPEED_RAMP:
    shared_motor_accel = cmd.param_raw;
    break;

  default: {
    CmdPacketRS485 rs485_cmd;
    rs485_cmd.sync = RS485_SYNC_WORD;
    rs485_cmd.type = RS485_TYPE_CMD;
    rs485_cmd.cmd_seq = hdr->sequence & 0xFF;
    rs485_cmd.cmd = cmd.cmd;
    rs485_cmd.param_raw = cmd.param_raw;
    rs485_cmd.crc = crc32(&rs485_cmd.type, sizeof(rs485_cmd) - 6);

    TxItem item;
    memcpy(item.data, &rs485_cmd, sizeof(rs485_cmd));
    item.len = sizeof(rs485_cmd);
    cmd_tx_queue.push(item);

    led_flash_timestamps[3] = millis(); // TX Flash
    break;
  }
  }
  return true;
}

// ===== SETUP CORE 0 =====
void network_init() {
  pinMode(W5500_RST_PIN, OUTPUT);
  digitalWrite(W5500_RST_PIN, LOW);
  delay(100);
  digitalWrite(W5500_RST_PIN, HIGH);
  delay(500);
  pinMode(W5500_INT_PIN, INPUT_PULLUP);

  SPI.setRX(W5500_MISO_PIN);
  SPI.setTX(W5500_MOSI_PIN);
  SPI.setSCK(W5500_SCK_PIN);
  SPI.begin();
  Ethernet.init(W5500_CS_PIN);

  // Skip DHCP to ensure immediate connection like v0.2
  Ethernet.begin(mac, myIP, gateway, gateway, subnet);

  if (Ethernet.hardwareStatus() == EthernetNoHardware) {
    ethernet_online = false;
    return;
  }

  // Start our own DHCP server for direct connections
  dhcpUdp.begin(67);
  dhcpServer.begin(&dhcpUdp, myIP, subnet);
  dhcp_server_active = true;

  server.begin();
  udp.begin(UDP_DISCOVERY_PORT);
  ethernet_online = true;

  mdns.begin(Ethernet.localIP(), "mgf-stator");
  mdns.addServiceRecord("mgf", TCP_PORT, MDNSServiceTCP);
}

void setup() {
  rs485.begin(UART_HW, RS485_BAUD, RS485_TX_PIN, RS485_RX_PIN, RS485_CTRL_PIN,
              255, rs485_rx_buf, RX_RING_SIZE);

  init_pio_encoder();
  network_init();

  add_repeating_timer_us(-100, enc_timer_callback, NULL, &enc_timer);
  watchdog_enable(5000, true);
}

// ===== SETUP CORE 1 =====
void setup1() {
  pinMode(LED_PIN, OUTPUT);
  strip.begin();
  strip.setBrightness(LED_BRIGHT);

  pinMode(SERVO_PIN, OUTPUT);
  digitalWrite(SERVO_PIN, LOW);
  pinMode(PULSE_CLEAR_PIN, OUTPUT);
  digitalWrite(PULSE_CLEAR_PIN, LOW);
  pinMode(ALARM_RESET_PIN, OUTPUT);
  digitalWrite(ALARM_RESET_PIN, LOW);

  engine.init();
  stepper = engine.stepperConnectToPin(MOTOR_STEP_PIN);
  if (stepper) {
    stepper->setDirectionPin(MOTOR_DIR_PIN);
    stepper->setAutoEnable(true);
    stepper->setAcceleration(shared_motor_accel);
  }
}

// ===== LOOP CORE 1 =====
void loop1() {
  if (millis() - led_timer >= 33) {
    led_timer = millis();
    led_anim_phase++;

    strip.setPixelColor(0, ethernet_online
                               ? (dhcp_server_active ? strip.Color(0, 100, 100)
                                                     : strip.Color(0, 100, 0))
                               : strip.Color(100, 0, 0));
    strip.setPixelColor(1, (millis() - led_flash_timestamps[1] < 50)
                               ? strip.Color(0, 0, 100)
                               : 0);
    strip.setPixelColor(2, (millis() - led_flash_timestamps[2] < 50)
                               ? strip.Color(100, 50, 0)
                               : 0);
    strip.setPixelColor(3, (millis() - led_flash_timestamps[3] < 50)
                               ? strip.Color(50, 0, 100)
                               : 0);
    strip.setPixelColor(4, (millis() - led_flash_timestamps[4] < 200)
                               ? strip.Color(100, 0, 0)
                               : 0);
    strip.setPixelColor(5, (shared_ethernet_connected)
                               ? strip.Color(0, 50, 50)
                               : strip.Color(20, 20, 0));

    int32_t enc = getRealEncoder();
    static int32_t last_enc = 0;
    if (enc != last_enc) {
      led6_state = !led6_state;
      last_enc = enc;
    }
    strip.setPixelColor(6, led6_state ? strip.Color(50, 50, 50) : 0);

    uint8_t b =
        (led_anim_phase < 128) ? led_anim_phase : (255 - led_anim_phase);
    strip.setPixelColor(7, strip.Color(b / 5, b / 5, b / 5));
    strip.show();
  }

  if (stepper) {
    float target = shared_motor_speed;
    stepper->setAcceleration(shared_motor_accel);
    stepper->setSpeedInHz(abs(target));
    if (target == 0)
      stepper->stopMove();
    else if (target > 0)
      stepper->runForward();
    else
      stepper->runBackward();
  }

  digitalWrite(SERVO_PIN, shared_servo_state);

  static bool pulse_clear_active = false;
  static uint32_t pulse_clear_start_time = 0;
  static bool pulse_alarm_active = false;
  static uint32_t pulse_alarm_start_time = 0;

  if (shared_pulse_clear_req) {
    digitalWrite(PULSE_CLEAR_PIN, HIGH);
    pulse_clear_start_time = millis();
    pulse_clear_active = true;
    shared_pulse_clear_req = false;
  }
  if (shared_alarm_reset_req) {
    digitalWrite(ALARM_RESET_PIN, HIGH);
    pulse_alarm_start_time = millis();
    pulse_alarm_active = true;
    shared_alarm_reset_req = false;
  }

  if (pulse_clear_active && (millis() - pulse_clear_start_time >= 100)) {
    digitalWrite(PULSE_CLEAR_PIN, LOW);
    pulse_clear_active = false;
  }
  if (pulse_alarm_active && (millis() - pulse_alarm_start_time >= 100)) {
    digitalWrite(ALARM_RESET_PIN, LOW);
    pulse_alarm_active = false;
  }

  delay(1);
}

// ===== LOOP CORE 0 =====
void process_tcp_tx() {
  if (!ethernet_online || !client || !client.connected()) {
    tcp_queue.clear();
    shared_ethernet_connected = false;
    return;
  }
  shared_ethernet_connected = true;

  const size_t BATCH_SIZE = 1460;
  static uint8_t batch[BATCH_SIZE];
  size_t batch_len = 0;

  while (!tcp_queue.empty()) {
    if (batch_len + 48 > BATCH_SIZE)
      break;

    TcpBufferItem item;
    tcp_queue.pop(item);
    memcpy(batch + batch_len, item.data, item.len);
    batch_len += item.len;
  }

  if (batch_len > 0) {
    client.write(batch, batch_len);
    led_flash_timestamps[1] = millis(); // TX flash
  }
}

void loop() {
  watchdog_update();

  if (ethernet_online) {
    if (dhcp_server_active) {
      dhcpServer.poll();
    } else {
      Ethernet.maintain();
    }
    mdns.run();

    int pktSize = udp.parsePacket();
    if (pktSize) {
      char pktBuf[32];
      udp.read(pktBuf, 32);
      if (strncmp(pktBuf, "DISCOVER_MGF", 12) == 0) {
        char res[64];
        IPAddress actualIP = Ethernet.localIP();
        snprintf(res, sizeof(res), "MGF_STATOR:%d.%d.%d.%d:%d", actualIP[0],
                 actualIP[1], actualIP[2], actualIP[3], TCP_PORT);
        udp.beginPacket(udp.remoteIP(), udp.remotePort());
        udp.write(res);
        udp.endPacket();
      }
    }

    EthernetClient newClient = server.accept();
    if (newClient) {
      if (client && client.connected())
        client.stop();
      client = newClient;
      tcp_rx_head = tcp_rx_tail = 0;
      tcp_queue.clear();
    }

    if (client && client.connected()) {
      int avail = client.available();
      if (avail > 0) {
        int to_read = (TCP_RX_BUF_SIZE - tcp_rx_head);
        if (avail < to_read)
          to_read = avail;

        int readCount = client.read(&tcp_rx_buf[tcp_rx_head], to_read);
        if (readCount > 0) {
          tcp_rx_head += readCount;

          while (tcp_rx_head - tcp_rx_tail >= sizeof(TcpHeader)) {
            TcpHeader *hdr = (TcpHeader *)&tcp_rx_buf[tcp_rx_tail];
            if (hdr->magic != MGF_TCP_MAGIC) {
              tcp_rx_tail++;
              continue;
            }

            size_t total_len = sizeof(TcpHeader) + hdr->length + 4;
            if (total_len > 256) {
              tcp_rx_tail++;
              continue;
            }

            if (tcp_rx_head - tcp_rx_tail >= total_len) {
              if (handleHostCommand(&tcp_rx_buf[tcp_rx_tail], total_len)) {
                tcp_rx_tail += total_len;
              } else {
                tcp_rx_tail++; // CRC mismatch, slide window by 1 byte to resynchronize
              }
            } else {
              break;
            }
          }

          if (tcp_rx_tail > 0 && tcp_rx_head == tcp_rx_tail) {
            tcp_rx_head = tcp_rx_tail = 0;
          } else if (tcp_rx_head >= TCP_RX_BUF_SIZE) {
            memmove(tcp_rx_buf, &tcp_rx_buf[tcp_rx_tail],
                    tcp_rx_head - tcp_rx_tail);
            tcp_rx_head -= tcp_rx_tail;
            tcp_rx_tail = 0;
          }
        }
      }
    }
    process_tcp_tx();
  }

  if (!rs485.is_tx_busy()) {
    TxItem tx;
    if (cmd_tx_queue.pop(tx))
      rs485.send(tx.data, tx.len);
    else if (enc_tx_queue.pop(tx))
      rs485.send(tx.data, tx.len);
  }

  parser.parse(rs485.rx_write_pos(), on_rs485_packet);

  if (millis() - last_rotor_packet_time > 1000) {
    rotor_online = false;
  }

  static uint32_t last_status_ms = 0;
  if (millis() - last_status_ms >= 1000) {
    last_status_ms = millis();
    TcpStatus status;
    status.uptime_ms = millis();
    status.motor_speed_hz = shared_motor_speed / MOTOR_STEPS_PER_REV;
    status.encoder_position = getRealEncoder();
    status.encoder_ppr = current_enc_ppr;
    status.rotor_online = rotor_online;
    status.rs485_error_count = 0;
    status.rotor_error_count = 0;
    status.tcp_queue_depth = tcp_queue.count();
    push_tcp_packet(TCP_TYPE_STATUS, &status, sizeof(TcpStatus));
  }

  static uint32_t last_enc_tcp = 0;
  if (millis() - last_enc_tcp >= 50) {
    last_enc_tcp = millis();
    TcpEncoderUpdate enc;
    enc.timestamp = micros();
    enc.encoder = getRealEncoder();
    push_tcp_packet(TCP_TYPE_ENC_UPDATE, &enc, sizeof(TcpEncoderUpdate));
  }
}