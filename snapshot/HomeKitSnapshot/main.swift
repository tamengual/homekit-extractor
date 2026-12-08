// HomeKitSnapshot: copies ~/Library/HomeKit/core.sqlite to a snapshots folder and quits.
//
// The app holds the Full Disk Access grant so terminals and agents do not need it.
// It reads no arguments, environment variables or config files. Paths are constants;
// the test build (-D SNAPSHOT_TEST) gets both baked in by scripts/build_snapshot_app.sh.
// Every run writes last-run.json next to the snapshots, because `open -W` relays no output.

import Foundation
import SQLite3

let keepCount = 5

#if SNAPSHOT_TEST
let sourcePath = testSourcePath
let destDir = testDestDir
#else
// getpwuid, not NSHomeDirectory(): CoreFoundation honours CFFIXED_USER_HOME.
let home = String(cString: getpwuid(getuid())!.pointee.pw_dir)
let sourcePath = home + "/Library/HomeKit/core.sqlite"
let destDir = home + "/Library/Application Support/homekit-extractor/snapshots"
#endif

struct SnapshotError: Error { let message: String }

let fdaHint = "Full Disk Access is missing: grant it to HomeKitSnapshot.app in "
    + "System Settings > Privacy & Security > Full Disk Access, then run it again."

func sqliteMessage(_ db: OpaquePointer?, _ rc: Int32) -> String {
    let detail = db.map { String(cString: sqlite3_errmsg($0)) } ?? String(cString: sqlite3_errstr(rc))
    return "\(detail) (code \(rc))"
}

func makeDirs(_ path: String) throws {
    var current = ""
    for part in path.split(separator: "/") {
        current += "/" + part
        if mkdir(current, 0o700) != 0 && errno != EEXIST {
            throw SnapshotError(message: "cannot create \(current): \(String(cString: strerror(errno)))")
        }
    }
    chmod(path, 0o700)
}

func isoNow(_ date: Date = Date()) -> String {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return formatter.string(from: date)
}

func writeStatus(snapshot: String?, error: String?) {
    let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "unknown"
    let status: [String: Any] = [
        "ok": error == nil,
        "snapshot": snapshot ?? NSNull(),
        "error": error ?? NSNull(),
        "finishedAt": isoNow(),
        "appVersion": version,
    ]
    guard let data = try? JSONSerialization.data(withJSONObject: status, options: [.prettyPrinted, .sortedKeys]) else { return }
    let tmp = destDir + "/.last-run.json.tmp"
    let fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0o600)
    guard fd >= 0 else { return }
    let written = data.withUnsafeBytes { write(fd, $0.baseAddress, data.count) }
    close(fd)
    if written == data.count { rename(tmp, destDir + "/last-run.json") } else { unlink(tmp) }
}

func copyDatabase(to tmp: String) throws {
    // Probe first: without Full Disk Access the failure is EPERM here, not an opaque SQLite code.
    let probe = open(sourcePath, O_RDONLY)
    if probe < 0 {
        if errno == EPERM || errno == EACCES { throw SnapshotError(message: fdaHint) }
        throw SnapshotError(message: "cannot open \(sourcePath): \(String(cString: strerror(errno)))")
    }
    close(probe)

    var src: OpaquePointer?
    var dst: OpaquePointer?
    defer { sqlite3_close(src); sqlite3_close(dst) }
    let encoded = sourcePath.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? sourcePath
    var rc = sqlite3_open_v2("file:\(encoded)?mode=ro", &src, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, nil)
    if rc != SQLITE_OK { throw SnapshotError(message: openFailure(src, rc)) }
    sqlite3_busy_timeout(src, 5000)

    rc = sqlite3_open_v2(tmp, &dst, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, nil)
    if rc != SQLITE_OK { throw SnapshotError(message: "cannot create snapshot: \(sqliteMessage(dst, rc))") }
    sqlite3_busy_timeout(dst, 5000)

    // Online backup captures committed WAL content; a plain file copy would not.
    guard let backup = sqlite3_backup_init(dst, "main", src, "main") else {
        throw SnapshotError(message: "cannot start backup: " + sqliteMessage(dst, sqlite3_errcode(dst)))
    }
    rc = sqlite3_backup_step(backup, -1)
    sqlite3_backup_finish(backup)
    if rc != SQLITE_DONE {
        // A write error on the copy is recorded on the destination handle; anything else is the source.
        if sqlite3_errcode(dst) != SQLITE_OK {
            throw SnapshotError(message: "cannot write snapshot: " + sqliteMessage(dst, rc))
        }
        throw SnapshotError(message: openFailure(src, rc))
    }

    // The backup copies the WAL flag; switch the copy back so reading it leaves no -wal/-shm behind.
    rc = sqlite3_exec(dst, "PRAGMA journal_mode=DELETE", nil, nil, nil)
    if rc != SQLITE_OK { throw SnapshotError(message: "cannot set journal mode: \(sqliteMessage(dst, rc))") }
}

func openFailure(_ db: OpaquePointer?, _ rc: Int32) -> String {
    if [SQLITE_CANTOPEN, SQLITE_AUTH, SQLITE_PERM].contains(rc) { return fdaHint + " " + sqliteMessage(db, rc) }
    return "cannot read the HomeKit database: " + sqliteMessage(db, rc)
}

func applyRetention(keeping newest: String) {
    // Only this app's own names; the snapshot just written always survives.
    let others = ((try? FileManager.default.contentsOfDirectory(atPath: destDir)) ?? [])
        .filter { $0 != newest && $0.range(of: "^core-[0-9]{8}-[0-9]{6}\\.sqlite$", options: .regularExpression) != nil }
        .sorted()
    for name in others.dropLast(keepCount - 1) { unlink(destDir + "/" + name) }
}

func run() -> (snapshot: String?, error: String?) {
    do {
        try makeDirs(destDir)
    } catch let e as SnapshotError {
        FileHandle.standardError.write(Data((e.message + "\n").utf8))
        exit(1)
    } catch { exit(1) }

    umask(0o077)
    let tmp = destDir + "/.snapshot-tmp.sqlite"
    unlink(tmp)
    do {
        try copyDatabase(to: tmp)
        chmod(tmp, 0o600)
        // SQLite can leave the -shm of the WAL-mode connection behind after the switch to DELETE.
        for suffix in ["-journal", "-wal", "-shm"] { unlink(tmp + suffix) }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "UTC")
        formatter.dateFormat = "yyyyMMdd-HHmmss"
        let final = destDir + "/core-" + formatter.string(from: Date()) + ".sqlite"
        if rename(tmp, final) != 0 {
            throw SnapshotError(message: "cannot move snapshot into place: \(String(cString: strerror(errno)))")
        }
        applyRetention(keeping: (final as NSString).lastPathComponent)
        return (final, nil)
    } catch let e as SnapshotError {
        for suffix in ["", "-journal", "-wal", "-shm"] { unlink(tmp + suffix) }
        return (nil, e.message)
    } catch {
        return (nil, "\(error)")
    }
}

let result = run()
writeStatus(snapshot: result.snapshot, error: result.error)
exit(result.error == nil ? 0 : 1)
