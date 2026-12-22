import Foundation
import Network
import PhoneCamKit
import os

/// The TCP server on port 4747, found by the PC as `_phonecam._tcp`. It only moves bytes: the
/// rules are in `ServerCore`. Everything runs on `queue`, and `start`/`stop` must be called on it.
final class StreamListener {
    static let port: UInt16 = 4747

    /// A problem appeared (true) or is gone (false): `localNetworkDenied` or `portInUse`.
    var onProblem: (Problem, Bool) -> Void = { _, _ in }

    private let core: ServerCore
    private let queue: DispatchQueue
    private let log = Logger(subsystem: "pixe11", category: "listener")
    private var listener: NWListener?
    private var timer: DispatchSourceTimer?
    /// Seconds the listener could not open, for example until the user allows the local network.
    private var waited: Int?

    init(core: ServerCore, queue: DispatchQueue) {
        self.core = core
        self.queue = queue
    }

    func start() {
        guard timer == nil else { return }
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 1, repeating: 1)
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            core.tick()
            if let seconds = waited {
                waited = seconds + 1
                if seconds >= 3 { close() }   // do not rely on iOS to try again after "Allow"
            }
            if listener == nil { listen() }   // the port was in use, or the network failed: try again
        }
        timer.resume()
        self.timer = timer
        listen()
    }

    func stop() {
        timer?.cancel()
        timer = nil
        close()
        core.stop()
    }

    private func close() {
        listener?.stateUpdateHandler = { [log] state in
            if case .cancelled = state { log.notice("port closed") }
        }
        listener?.newConnectionHandler = nil
        listener?.cancel()
        listener = nil
        waited = nil
    }

    private func listen() {
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        let parameters = NWParameters(tls: nil, tcp: tcp)
        parameters.allowLocalEndpointReuse = true
        parameters.prohibitedInterfaceTypes = [.cellular]   // never reachable from the mobile network
        do {
            let listener = try NWListener(using: parameters, on: NWEndpoint.Port(rawValue: Self.port)!)
            listener.service = NWListener.Service(name: "iPhone", type: "_phonecam._tcp")
            listener.stateUpdateHandler = { [weak self] in self?.changed($0) }
            listener.newConnectionHandler = { [weak self] in self?.accept($0) }
            listener.start(queue: queue)
            self.listener = listener
        } catch {
            log.error("no listener: \(String(describing: error), privacy: .public)")
        }
    }

    private func changed(_ state: NWListener.State) {
        switch state {
        case .ready:
            waited = nil
            log.notice("port open")
            onProblem(.portInUse, false)
            onProblem(.localNetworkDenied, false)
        case .waiting(let error):
            if waited == nil { waited = 0 }
            report(error)
        case .failed(let error):
            report(error)
            close()   // the timer opens a new one
        default:
            break
        }
    }

    private func report(_ error: NWError) {
        log.error("listener: \(String(describing: error), privacy: .public)")
        switch error {
        case .dns(let code) where code == DNSServiceErrorType(kDNSServiceErr_PolicyDenied):
            onProblem(.localNetworkDenied, true)
        case .posix(.EADDRINUSE):
            onProblem(.portInUse, true)
        default:
            break
        }
    }

    private func accept(_ connection: NWConnection) {
        let link = ConnectionLink(connection)
        link.onData = { [weak self, unowned link] in self?.core.received($0, from: link) }
        link.onClosed = { [weak self, unowned link] in self?.core.closed(link) }
        core.opened(link)
        link.start(on: queue)
    }
}

/// One TCP connection. `ServerCore` keeps it alive while the session lasts.
private final class ConnectionLink: Link {
    var onData: (Data) -> Void = { _ in }
    var onClosed: () -> Void = {}
    private let connection: NWConnection
    private var isClosed = false

    init(_ connection: NWConnection) {
        self.connection = connection
    }

    func start(on queue: DispatchQueue) {
        guard !isClosed else { return }   // refused: too many unpaired links
        connection.stateUpdateHandler = { [weak self] state in
            if case .failed = state { self?.ended() }
        }
        connection.start(queue: queue)
        receive()
    }

    func send(_ data: Data, done: @escaping () -> Void) {
        connection.send(content: data, completion: .contentProcessed { [weak self] error in
            if error == nil { done() } else { self?.ended() }
        })
    }

    func finish(sending data: Data) {
        isClosed = true
        connection.send(content: data, contentContext: .finalMessage, isComplete: true,
                        completion: .contentProcessed { [connection] _ in connection.cancel() })
    }

    func close() {
        isClosed = true
        connection.cancel()
    }

    private func receive() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 1 << 16) { [weak self] data, _, isComplete, error in
            guard let self, !isClosed else { return }
            if let data, !data.isEmpty { onData(data) }
            if isComplete || error != nil {
                ended()
            } else if !isClosed {
                receive()
            }
        }
    }

    private func ended() {
        guard !isClosed else { return }
        onClosed()   // the server closes this link in turn
    }
}
