// Mopeka Helper
//
// Small background app that scans for Mopeka Pro Bluetooth LE broadcasts with
// CoreBluetooth and forwards them to the Indigo Mopeka plugin as JSON over UDP
// on 127.0.0.1.
//
// It exists because macOS checks Bluetooth permission against the app that is
// responsible for a process. Indigo plugin hosts are attributed to IndigoServer,
// so using Bluetooth inside the plugin gets the process killed. This helper is
// launched through LaunchServices (open), so it is its own responsible app and
// carries its own NSBluetoothAlwaysUsageDescription.
//
// Arguments: --port <udp port> --parent <plugin pid> --token <shared token>
// Exits when the parent process goes away or on SIGTERM.

import CoreBluetooth
import Darwin
import Foundation

struct Arguments {
    var port: UInt16 = 0
    var parent: Int32 = 0
    var token: String = ""
}

func parseArguments() -> Arguments {
    var result = Arguments()
    var iterator = CommandLine.arguments.dropFirst().makeIterator()
    while let key = iterator.next() {
        switch key {
        case "--port":
            if let value = iterator.next(), let port = UInt16(value) { result.port = port }
        case "--parent":
            if let value = iterator.next(), let pid = Int32(value) { result.parent = pid }
        case "--token":
            if let value = iterator.next() { result.token = value }
        default:
            break
        }
    }
    return result
}

final class UDPSender {
    private let fd: Int32
    private var address = sockaddr_in()

    init(port: UInt16) {
        fd = socket(AF_INET, SOCK_DGRAM, 0)
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = port.bigEndian
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
    }

    func send(_ message: [String: Any]) {
        guard fd >= 0, let data = try? JSONSerialization.data(withJSONObject: message) else { return }
        var target = address
        data.withUnsafeBytes { (buffer: UnsafeRawBufferPointer) in
            withUnsafePointer(to: &target) { pointer in
                pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { socketAddress in
                    _ = sendto(fd, buffer.baseAddress, buffer.count, 0, socketAddress,
                               socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
        }
    }
}

final class MopekaScanner: NSObject, CBCentralManagerDelegate {
    private let sender: UDPSender
    private let token: String
    private var central: CBCentralManager!
    private let serviceUUID = CBUUID(string: "FEE5")

    init(sender: UDPSender, token: String) {
        self.sender = sender
        self.token = token
        super.init()
        central = CBCentralManager(delegate: self, queue: nil)
    }

    private func stateName(_ state: CBManagerState) -> String {
        switch state {
        case .poweredOn: return "poweredOn"
        case .poweredOff: return "poweredOff"
        case .unauthorized: return "unauthorized"
        case .unsupported: return "unsupported"
        case .resetting: return "resetting"
        case .unknown: return "unknown"
        @unknown default: return "unknown"
        }
    }

    func sendStatus() {
        sender.send([
            "type": "status",
            "token": token,
            "state": stateName(central.state),
            "pid": Int(getpid()),
        ])
    }

    func centralManagerDidUpdateState(_ manager: CBCentralManager) {
        sendStatus()
        if manager.state == .poweredOn {
            manager.scanForPeripherals(
                withServices: [serviceUUID],
                options: [CBCentralManagerScanOptionAllowDuplicatesKey: true]
            )
        }
    }

    func centralManager(_ manager: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        guard let data = advertisementData[CBAdvertisementDataManufacturerDataKey] as? Data,
              data.count >= 2 else { return }
        let bytes = [UInt8](data)
        let company = UInt16(bytes[0]) | (UInt16(bytes[1]) << 8)
        guard company == 0x0059 else { return }
        let payload = bytes[2...].map { String(format: "%02x", $0) }.joined()
        var message: [String: Any] = [
            "type": "adv",
            "token": token,
            "id": peripheral.identifier.uuidString,
            "rssi": RSSI.intValue,
            "payload": payload,
        ]
        if let name = advertisementData[CBAdvertisementDataLocalNameKey] as? String {
            message["name"] = name
        }
        sender.send(message)
    }
}

let arguments = parseArguments()
if arguments.port == 0 {
    FileHandle.standardError.write("usage: MopekaHelper --port N --parent PID --token T\n".data(using: .utf8)!)
    exit(2)
}

signal(SIGTERM) { _ in exit(0) }

let sender = UDPSender(port: arguments.port)
let scanner = MopekaScanner(sender: sender, token: arguments.token)

let heartbeat = Timer(timeInterval: 10.0, repeats: true) { _ in
    if arguments.parent > 0 && kill(arguments.parent, 0) != 0 && errno == ESRCH {
        exit(0)
    }
    scanner.sendStatus()
}
RunLoop.main.add(heartbeat, forMode: .default)
RunLoop.main.run()
