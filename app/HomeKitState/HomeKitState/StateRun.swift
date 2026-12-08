import Foundation
import HomeKit

// Read-only by design: this target only reads HomeKit configuration and
// characteristic values. scripts/check_homekitstate_readonly.sh enforces that
// no HomeKit mutating API appears in these sources.

enum Limits {
    /// First run waits here for the user to answer the HomeKit privacy prompt.
    static let homesWait: TimeInterval = 180
    static let concurrentAccessories = 8
    static let perAccessory: TimeInterval = 8
    static let overall: TimeInterval = 60
}

enum ExitCode: Int32 {
    case ok = 0
    case denied = 2
    case noHomes = 3
    case homesTimeout = 4
    case encoding = 5

    /// Stable token for the stderr line; scripts/homekit_state.py matches it.
    var token: String {
        switch self {
        case .ok: return "ok"
        case .denied: return "denied"
        case .noHomes: return "no_homes"
        case .homesTimeout: return "homes_timeout"
        case .encoding: return "encoding"
        }
    }
}

/// Writes one line `HomeKitState: error=<token> <message>` to stderr and exits.
/// `open -W` does not relay exit codes, so the wrapper reads this line instead.
func fail(_ code: ExitCode, _ message: String) -> Never {
    FileHandle.standardError.write(Data("HomeKitState: error=\(code.token) \(message)\n".utf8))
    exit(code.rawValue)
}

/// One-shot resume guard: whichever of the HomeKit completion or the timer
/// fires first wins; the loser is a no-op.
/// Adapted from HomeClaw's ReadResumeGuard (MIT, Omar Shahine,
/// github.com/omarshahine/HomeClaw, Sources/homeclaw/HomeKit/HomeKitManager.swift).
final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var claimed = false
    func claim() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if claimed { return false }
        claimed = true
        return true
    }
}

enum ReadOutcome {
    case ok
    case failed(NSError)
    case timedOut(TimeInterval)
    case notAttempted
}

enum WaitOutcome {
    case ready
    case denied(HMHomeManagerAuthorizationStatus)
    case timedOut
}

@MainActor
final class StateRun: NSObject, HMHomeManagerDelegate {
    private var manager: HMHomeManager?
    private var homesLoaded = false
    private var waitResolver: ((WaitOutcome) -> Void)?

    private var queue: [HMAccessory] = []
    private var nextIndex = 0
    private var outcomes: [UUID: ReadOutcome] = [:]

    func start() async {
        let manager = HMHomeManager()
        self.manager = manager
        manager.delegate = self

        switch await waitForHomes() {
        case .timedOut:
            fail(.homesTimeout, "timed out after \(Int(Limits.homesWait))s waiting for HomeKit homes (privacy prompt unanswered, or homed not responding)")
        case .denied(let status):
            fail(.denied, "HomeKit access not authorized (authorizationStatus=\(status.rawValue)); allow HomeKitState in System Settings > Privacy & Security > HomeKit")
        case .ready:
            break
        }

        let homes = manager.homes
        if homes.isEmpty {
            fail(.noHomes, "HomeKit returned no homes")
        }

        let started = Date()
        await readAll(homes: homes)
        let readSeconds = Date().timeIntervalSince(started)

        let document = buildDocument(homes: homes, readSeconds: readSeconds)
        guard JSONSerialization.isValidJSONObject(document),
              let data = try? JSONSerialization.data(
                withJSONObject: document,
                options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        else {
            fail(.encoding, "could not encode state as JSON")
        }
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
        exit(ExitCode.ok.rawValue)
    }

    // MARK: - Waiting for homes and authorization

    private func waitForHomes() async -> WaitOutcome {
        await withCheckedContinuation { (continuation: CheckedContinuation<WaitOutcome, Never>) in
            let once = Once()
            waitResolver = { outcome in
                if once.claim() { continuation.resume(returning: outcome) }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + Limits.homesWait) { [weak self] in
                self?.waitResolver?(.timedOut)
            }
            evaluateReadiness()
        }
    }

    private func evaluateReadiness() {
        guard let manager else { return }
        let status = manager.authorizationStatus
        if status.contains(.determined) && !status.contains(.authorized) {
            waitResolver?(.denied(status))
            return
        }
        if homesLoaded && status.contains(.authorized) {
            waitResolver?(.ready)
        }
    }

    nonisolated func homeManagerDidUpdateHomes(_ manager: HMHomeManager) {
        Task { @MainActor in
            self.homesLoaded = true
            self.evaluateReadiness()
        }
    }

    nonisolated func homeManager(_ manager: HMHomeManager, didUpdate status: HMHomeManagerAuthorizationStatus) {
        Task { @MainActor in self.evaluateReadiness() }
    }

    // MARK: - Reading values

    static func shouldRead(_ characteristic: HMCharacteristic) -> Bool {
        let properties = characteristic.properties
        return properties.contains(HMCharacteristicPropertyReadable)
            && !properties.contains(HMCharacteristicPropertyHidden)
    }

    private func readAll(homes: [HMHome]) async {
        queue = homes.flatMap { $0.accessories }
        nextIndex = 0
        let overallDeadline = Date().addingTimeInterval(Limits.overall)
        let workerCount = min(Limits.concurrentAccessories, queue.count)
        let workers = (0..<workerCount).map { _ in
            Task { @MainActor in
                while let accessory = self.takeNextAccessory() {
                    await self.readAccessory(accessory, overallDeadline: overallDeadline)
                }
            }
        }
        for worker in workers { await worker.value }
    }

    private func takeNextAccessory() -> HMAccessory? {
        guard nextIndex < queue.count else { return nil }
        defer { nextIndex += 1 }
        return queue[nextIndex]
    }

    private func readAccessory(_ accessory: HMAccessory, overallDeadline: Date) async {
        let deadline = min(Date().addingTimeInterval(Limits.perAccessory), overallDeadline)
        let characteristics = accessory.services
            .flatMap { $0.characteristics }
            .filter(StateRun.shouldRead)
        let reads = characteristics.map { characteristic in
            Task { @MainActor in
                (characteristic.uniqueIdentifier, await self.readOne(characteristic, deadline: deadline))
            }
        }
        for read in reads {
            let (id, outcome) = await read.value
            outcomes[id] = outcome
        }
    }

    /// readValue raced against a timer. The completion-handler form is used
    /// because HomeKit can leave a read pending indefinitely and the async
    /// form ignores task cancellation.
    /// Adapted from HomeClaw's readValueWithTimeout (MIT, Omar Shahine,
    /// github.com/omarshahine/HomeClaw, Sources/homeclaw/HomeKit/HomeKitManager.swift).
    private func readOne(_ characteristic: HMCharacteristic, deadline: Date) async -> ReadOutcome {
        let timeout = deadline.timeIntervalSinceNow
        if timeout <= 0 { return .notAttempted }
        return await withCheckedContinuation { (continuation: CheckedContinuation<ReadOutcome, Never>) in
            let once = Once()
            let timer = DispatchWorkItem {
                if once.claim() { continuation.resume(returning: .timedOut(timeout)) }
            }
            characteristic.readValue { error in
                timer.cancel()
                guard once.claim() else { return }
                if let error {
                    continuation.resume(returning: .failed(error as NSError))
                } else {
                    continuation.resume(returning: .ok)
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + timeout, execute: timer)
        }
    }

    // MARK: - JSON

    private struct Counts {
        var homes = 0
        var accessories = 0
        var reachableAccessories = 0
        var services = 0
        var characteristics = 0
        var readAttempted = 0
        var live = 0
        var cachedFallback = 0
        var noValue = 0

        var dictionary: [String: Any] {
            [
                "homes": homes,
                "accessories": accessories,
                "reachableAccessories": reachableAccessories,
                "services": services,
                "characteristics": characteristics,
                "readable": readAttempted,
                "live": live,
                "cachedFallback": cachedFallback,
                "noValue": noValue,
            ]
        }
    }

    private func buildDocument(homes: [HMHome], readSeconds: TimeInterval) -> [String: Any] {
        var counts = Counts()
        counts.homes = homes.count
        let homesJSON: [[String: Any]] = homes.map { home in
            [
                "name": home.name,
                "uniqueIdentifier": home.uniqueIdentifier.uuidString,
                "accessories": home.accessories.map { accessoryJSON($0, counts: &counts) },
            ]
        }
        let formatter = ISO8601DateFormatter()
        return [
            "generatedAt": formatter.string(from: Date()),
            "complete": counts.cachedFallback == 0 && counts.noValue == 0,
            "readSeconds": (readSeconds * 10).rounded() / 10,
            "limits": [
                "concurrentAccessories": Limits.concurrentAccessories,
                "perAccessorySeconds": Limits.perAccessory,
                "overallSeconds": Limits.overall,
            ],
            "counts": counts.dictionary,
            "homes": homesJSON,
        ]
    }

    private func accessoryJSON(_ accessory: HMAccessory, counts: inout Counts) -> [String: Any] {
        counts.accessories += 1
        if accessory.isReachable { counts.reachableAccessories += 1 }
        let services: [[String: Any]] = accessory.services.map { service in
            counts.services += 1
            return [
                "uniqueIdentifier": service.uniqueIdentifier.uuidString,
                "type": service.serviceType,
                "name": service.name,
                "localizedDescription": service.localizedDescription,
                "isPrimaryService": service.isPrimaryService,
                "isUserInteractive": service.isUserInteractive,
                "characteristics": service.characteristics.map {
                    characteristicJSON($0, reachable: accessory.isReachable, counts: &counts)
                },
            ]
        }
        return [
            "name": accessory.name,
            "uniqueIdentifier": accessory.uniqueIdentifier.uuidString,
            "room": accessory.room?.name ?? NSNull(),
            "isReachable": accessory.isReachable,
            "isBridged": accessory.isBridged,
            "category": [
                "type": accessory.category.categoryType,
                "localizedDescription": accessory.category.localizedDescription,
            ],
            "manufacturer": accessory.manufacturer ?? NSNull(),
            "model": accessory.model ?? NSNull(),
            "services": services,
        ]
    }

    static let numericFormats: Set<String> = [
        HMCharacteristicMetadataFormatInt, HMCharacteristicMetadataFormatFloat,
        HMCharacteristicMetadataFormatUInt8, HMCharacteristicMetadataFormatUInt16,
        HMCharacteristicMetadataFormatUInt32, HMCharacteristicMetadataFormatUInt64,
    ]

    private func characteristicJSON(
        _ characteristic: HMCharacteristic, reachable: Bool, counts: inout Counts
    ) -> [String: Any] {
        counts.characteristics += 1
        var value = StateRun.jsonValue(characteristic.value)
        var json: [String: Any] = [
            "uniqueIdentifier": characteristic.uniqueIdentifier.uuidString,
            "type": characteristic.characteristicType,
            "localizedDescription": characteristic.localizedDescription,
            "properties": characteristic.properties,
        ]
        // Bridged accessories send 0/1 as booleans on numeric characteristics
        // (Brightness, Contact Sensor State, Heating/Cooling State). Report the
        // number the format promises and flag the original type.
        if let number = characteristic.value as? NSNumber,
           CFGetTypeID(number) == CFBooleanGetTypeID(),
           let format = characteristic.metadata?.format,
           StateRun.numericFormats.contains(format) {
            value = number.boolValue ? 1 : 0
            json["raw_type"] = "bool"
        }
        json["value"] = value ?? NSNull()
        if let metadata = characteristic.metadata {
            var meta: [String: Any] = [:]
            if let format = metadata.format { meta["format"] = format }
            if let units = metadata.units { meta["units"] = units }
            if let minimum = metadata.minimumValue { meta["minimumValue"] = StateRun.jsonValue(minimum) }
            if let maximum = metadata.maximumValue { meta["maximumValue"] = StateRun.jsonValue(maximum) }
            if let step = metadata.stepValue { meta["stepValue"] = StateRun.jsonValue(step) }
            if !meta.isEmpty { json["metadata"] = meta }
        }

        guard StateRun.shouldRead(characteristic) else {
            // Not readable or hidden: never read; report HomeKit's cached value.
            json["read_attempted"] = false
            json["read_ok"] = NSNull()
            json["source"] = value == nil ? "none" : "cached"
            return json
        }

        counts.readAttempted += 1
        let outcome = outcomes[characteristic.uniqueIdentifier] ?? .notAttempted
        json["read_attempted"] = true
        var readOK = false
        if case .ok = outcome { readOK = true }
        // homed answers some reads of an unreachable accessory from its cache,
        // so a successful read there is still reported as cached, never live.
        if readOK && reachable {
            counts.live += 1
            json["read_ok"] = true
            json["source"] = "live"
            return json
        }
        json["read_ok"] = readOK
        if value == nil {
            counts.noValue += 1
            json["source"] = "none"
        } else {
            counts.cachedFallback += 1
            json["source"] = "cached"
        }
        switch outcome {
        case .failed(let error):
            json["error"] = [
                "domain": error.domain,
                "code": error.code,
                "message": error.localizedDescription,
            ]
        case .timedOut(let seconds):
            json["error"] = [
                "domain": "HomeKitState",
                "code": -1,
                "message": "readValue timed out after \(Int(seconds.rounded()))s",
            ]
        case .notAttempted:
            json["error"] = [
                "domain": "HomeKitState",
                "code": -2,
                "message": "not read: deadline reached before this read started",
            ]
        case .ok:
            break
        }
        return json
    }

    /// Converts a HomeKit value into something JSONSerialization accepts.
    static func jsonValue(_ raw: Any?) -> Any? {
        guard let raw else { return nil }
        switch raw {
        case let number as NSNumber:
            if CFGetTypeID(number) == CFBooleanGetTypeID() { return number.boolValue }
            return number.doubleValue.isFinite ? number : nil
        case let string as String:
            return string
        case let data as Data:
            return ["base64": data.base64EncodedString()]
        case let array as [Any]:
            return array.map { jsonValue($0) ?? NSNull() }
        case let dictionary as [String: Any]:
            return dictionary.mapValues { jsonValue($0) ?? NSNull() }
        default:
            return String(describing: raw)
        }
    }
}
