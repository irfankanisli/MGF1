#ifndef DHCP_SERVER_H
#define DHCP_SERVER_H

#include <Arduino.h>
#include <EthernetUdp.h>

// DHCP Constants
#define DHCP_SERVER_PORT 67
#define DHCP_CLIENT_PORT 68

#define DHCP_DISCOVER 1
#define DHCP_OFFER    2
#define DHCP_REQUEST  3
#define DHCP_DECLINE  4
#define DHCP_ACK      5
#define DHCP_NAK      6
#define DHCP_RELEASE  7

// DHCP Options
#define DHCP_OPT_SUBNET        1
#define DHCP_OPT_ROUTER        3
#define DHCP_OPT_DNS           6
#define DHCP_OPT_REQUESTED_IP  50
#define DHCP_OPT_LEASE_TIME    51
#define DHCP_OPT_MSG_TYPE      53
#define DHCP_OPT_SERVER_ID     54
#define DHCP_OPT_END           255

#define DHCP_LEASE_TIME 86400  // 24 hours

class DhcpServer {
public:
    DhcpServer() : _running(false), _nextIP(100) {}
    
    void begin(EthernetUDP* udp, IPAddress serverIP, IPAddress subnetMask) {
        _udp = udp;
        _serverIP = serverIP;
        _subnet = subnetMask;
        _running = true;
        
        // Pool: 169.254.1.100 - 169.254.1.200
        _poolStart = IPAddress(serverIP[0], serverIP[1], serverIP[2], 100);
        _poolEnd = IPAddress(serverIP[0], serverIP[1], serverIP[2], 200);
    }
    
    void stop() {
        _running = false;
    }
    
    void poll() {
        if (!_running) return;
        
        int packetSize = _udp->parsePacket();
        if (packetSize < 240) return;  // Min DHCP packet size
        
        uint8_t buffer[576];
        int len = _udp->read(buffer, sizeof(buffer));
        if (len < 240) return;
        
        // Check if it's a DHCP request (op=1 is request)
        if (buffer[0] != 1) return;
        
        // Get transaction ID
        uint32_t xid = (buffer[4] << 24) | (buffer[5] << 16) | (buffer[6] << 8) | buffer[7];
        
        // Get client MAC
        uint8_t clientMAC[6];
        memcpy(clientMAC, &buffer[28], 6);
        
        // Find DHCP message type
        uint8_t msgType = 0;
        IPAddress requestedIP(0, 0, 0, 0);
        
        int optIdx = 240;  // Options start after fixed header
        while (optIdx < len && buffer[optIdx] != DHCP_OPT_END) {
            uint8_t opt = buffer[optIdx++];
            if (opt == 0) continue;  // Padding
            
            uint8_t optLen = buffer[optIdx++];
            
            if (opt == DHCP_OPT_MSG_TYPE && optLen >= 1) {
                msgType = buffer[optIdx];
            } else if (opt == DHCP_OPT_REQUESTED_IP && optLen >= 4) {
                requestedIP = IPAddress(buffer[optIdx], buffer[optIdx+1], buffer[optIdx+2], buffer[optIdx+3]);
            }
            
            optIdx += optLen;
        }
        
        if (msgType == DHCP_DISCOVER) {
            IPAddress offerIP = getNextIP(clientMAC);
            sendResponse(buffer, xid, clientMAC, offerIP, DHCP_OFFER);
        } 
        else if (msgType == DHCP_REQUEST) {
            IPAddress ackIP = requestedIP;
            if (ackIP[0] == 0) {
                ackIP = getNextIP(clientMAC);
            }
            sendResponse(buffer, xid, clientMAC, ackIP, DHCP_ACK);
        }
    }

private:
    EthernetUDP* _udp;
    IPAddress _serverIP;
    IPAddress _subnet;
    IPAddress _poolStart;
    IPAddress _poolEnd;
    bool _running;
    uint8_t _nextIP;
    
    // Simple lease table
    struct Lease {
        uint8_t mac[6];
        uint8_t ip;
        uint32_t expires;
    };
    static const int MAX_LEASES = 10;
    Lease _leases[MAX_LEASES] = {};
    
    IPAddress getNextIP(uint8_t* mac) {
        // Check existing lease
        for (int i = 0; i < MAX_LEASES; i++) {
            if (memcmp(_leases[i].mac, mac, 6) == 0 && _leases[i].ip != 0) {
                return IPAddress(_serverIP[0], _serverIP[1], _serverIP[2], _leases[i].ip);
            }
        }
        
        // Find free slot and assign new IP
        for (int i = 0; i < MAX_LEASES; i++) {
            if (_leases[i].ip == 0 || millis() > _leases[i].expires) {
                memcpy(_leases[i].mac, mac, 6);
                _leases[i].ip = _nextIP++;
                if (_nextIP > 200) _nextIP = 100;
                _leases[i].expires = millis() + (DHCP_LEASE_TIME * 1000);
                return IPAddress(_serverIP[0], _serverIP[1], _serverIP[2], _leases[i].ip);
            }
        }
        
        // Fallback
        return IPAddress(_serverIP[0], _serverIP[1], _serverIP[2], _nextIP++);
    }
    
    void sendResponse(uint8_t* request, uint32_t xid, uint8_t* clientMAC, IPAddress offerIP, uint8_t msgType) {
        uint8_t response[300];
        memset(response, 0, sizeof(response));
        
        // BOOTP header
        response[0] = 2;           // op: reply
        response[1] = 1;           // htype: ethernet
        response[2] = 6;           // hlen: MAC length
        response[3] = 0;           // hops
        
        // Transaction ID
        response[4] = (xid >> 24) & 0xFF;
        response[5] = (xid >> 16) & 0xFF;
        response[6] = (xid >> 8) & 0xFF;
        response[7] = xid & 0xFF;
        
        // secs, flags
        response[8] = 0; response[9] = 0;
        response[10] = 0x80; response[11] = 0;  // Broadcast flag
        
        // yiaddr (your IP)
        response[16] = offerIP[0];
        response[17] = offerIP[1];
        response[18] = offerIP[2];
        response[19] = offerIP[3];
        
        // siaddr (server IP)
        response[20] = _serverIP[0];
        response[21] = _serverIP[1];
        response[22] = _serverIP[2];
        response[23] = _serverIP[3];
        
        // chaddr (client MAC)
        memcpy(&response[28], clientMAC, 6);
        
        // Magic cookie
        response[236] = 99;
        response[237] = 130;
        response[238] = 83;
        response[239] = 99;
        
        int optIdx = 240;
        
        // Option 53: DHCP Message Type
        response[optIdx++] = DHCP_OPT_MSG_TYPE;
        response[optIdx++] = 1;
        response[optIdx++] = msgType;
        
        // Option 54: Server Identifier
        response[optIdx++] = DHCP_OPT_SERVER_ID;
        response[optIdx++] = 4;
        response[optIdx++] = _serverIP[0];
        response[optIdx++] = _serverIP[1];
        response[optIdx++] = _serverIP[2];
        response[optIdx++] = _serverIP[3];
        
        // Option 51: Lease Time
        response[optIdx++] = DHCP_OPT_LEASE_TIME;
        response[optIdx++] = 4;
        response[optIdx++] = (DHCP_LEASE_TIME >> 24) & 0xFF;
        response[optIdx++] = (DHCP_LEASE_TIME >> 16) & 0xFF;
        response[optIdx++] = (DHCP_LEASE_TIME >> 8) & 0xFF;
        response[optIdx++] = DHCP_LEASE_TIME & 0xFF;
        
        // Option 1: Subnet Mask
        response[optIdx++] = DHCP_OPT_SUBNET;
        response[optIdx++] = 4;
        response[optIdx++] = _subnet[0];
        response[optIdx++] = _subnet[1];
        response[optIdx++] = _subnet[2];
        response[optIdx++] = _subnet[3];
        
        // Option 3: Router
        response[optIdx++] = DHCP_OPT_ROUTER;
        response[optIdx++] = 4;
        response[optIdx++] = _serverIP[0];
        response[optIdx++] = _serverIP[1];
        response[optIdx++] = _serverIP[2];
        response[optIdx++] = _serverIP[3];
        
        // End
        response[optIdx++] = DHCP_OPT_END;
        
        // Send to broadcast
        _udp->beginPacket(IPAddress(255, 255, 255, 255), DHCP_CLIENT_PORT);
        _udp->write(response, optIdx);
        _udp->endPacket();
    }
};

#endif // DHCP_SERVER_H