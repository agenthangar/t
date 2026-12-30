import AppKit
import SwiftUI
import RnnrCore

private struct Slate {
    let dark: Bool
    var surface: Color { color(dark ? 0x1e2833 : 0xe1e8ee) }
    var raised: Color { color(dark ? 0x293847 : 0xcedbe5) }
    var line: Color { color(dark ? 0x3c4d5e : 0xaebdc9) }
    var ink: Color { color(dark ? 0xedf3f8 : 0x1e2a34) }
    var muted: Color { color(dark ? 0xafc0cf : 0x4b5d6d) }
    var accent: Color { color(dark ? 0xf2a93b : 0xedac50) }
    var mark: Color { color(dark ? 0xf2a93b : 0x875015) }
    var danger: Color { color(dark ? 0xff9c9f : 0x962c32) }
    func pullRequestColor(_ state: String) -> Color {
        switch state.lowercased() {
        case "open": return color(dark ? 0x76c99c : 0x1a6848)
        case "merged": return color(dark ? 0xc29beb : 0x66369b)
        case "closed": return danger
        case "conflict": return mark
        default: return muted
        }
    }
    private func color(_ hex: UInt32) -> Color {
        Color(.sRGB, red: Double((hex >> 16) & 255) / 255,
              green: Double((hex >> 8) & 255) / 255, blue: Double(hex & 255) / 255, opacity: 1)
    }
}

struct SessionPopover: View {
    @ObservedObject var model: SessionModel
    let height: CGFloat
    @Environment(\.colorScheme) private var colorScheme
    @State private var showingHosts = false
    @State private var showingLegend = false
    @State private var controlsVisible = false
    @State private var filter = ""
    @State private var sort = SessionSort.source
    private var palette: Slate { Slate(dark: colorScheme == .dark) }
    private var visibleRows: [SessionRow] {
        let query = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        let rows = model.rows.filter { row in
            query.isEmpty || [row.slot, row.title, row.agent ?? "", row.hostLabel,
                              row.pullRequests.map { String($0.number) }.joined(separator: " ")]
                .joined(separator: " ").localizedCaseInsensitiveContains(query)
        }
        switch sort {
        case .source: return rows
        case .turn: return rows.sorted { ($0.lastTurn ?? .distantPast) > ($1.lastTurn ?? .distantPast) }
        case .session: return rows.sorted { $0.slot.localizedStandardCompare($1.slot) == .orderedAscending }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 12) {
                HStack(spacing: 7) {
                    if let fox = foxImage() {
                        Image(nsImage: fox).renderingMode(.template).resizable()
                            .scaledToFit().foregroundColor(palette.mark).frame(width: 25, height: 25)
                            .accessibilityHidden(true)
                    }
                    Text("rnnr").font(.system(size: 21, weight: .semibold))
                    Spacer()
                    Button { model.perform(.new) } label: {
                        Text("New ↗").font(.system(size: 12, weight: .semibold))
                            .padding(.horizontal, 10).padding(.vertical, 6)
                            .foregroundColor(Color(red: 23/255, green: 24/255, blue: 21/255))
                            .background(palette.accent, in: RoundedRectangle(cornerRadius: 6))
                    }.buttonStyle(.plain).modifier(KeyboardFocus(palette: palette))
                        .help("Start a new session in a new Terminal window")
                }
                HStack(spacing: 7) {
                    Text("Running sessions").font(.system(size: 13, weight: .semibold))
                    Text(String(visibleRows.count)).font(.system(size: 11)).foregroundColor(palette.muted)
                    Spacer()
                    Button { controlsVisible.toggle() } label: {
                        Image(systemName: "line.3.horizontal.decrease").frame(width: 25, height: 24)
                    }.buttonStyle(.plain).modifier(KeyboardFocus(palette: palette))
                        .accessibilityLabel("Filter and sort sessions").help("Filter and sort sessions")
                }
                if controlsVisible {
                    TextField("Filter sessions…", text: $filter)
                        .textFieldStyle(.roundedBorder).font(.system(size: 12))
                        .accessibilityLabel("Filter by title, session ID, agent, host, or PR number")
                    Picker("Sort", selection: $sort) {
                        Text("Default order").tag(SessionSort.source)
                        Text("Last turn").tag(SessionSort.turn)
                        Text("Session ID").tag(SessionSort.session)
                    }.font(.system(size: 11))
                }
            }.padding(.horizontal, 16).padding(.top, 15).padding(.bottom, 10)

            ScrollView(.vertical, showsIndicators: false) {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if visibleRows.isEmpty {
                        Text(model.rows.isEmpty ? (model.notice ?? "No running sessions.") : "No matching sessions.")
                            .font(.system(size: 12)).foregroundColor(palette.muted)
                            .padding(.horizontal, 10).padding(.vertical, 20)
                    }
                    ForEach(visibleRows) { row in
                        SessionEntry(row: row, palette: palette,
                                     open: { model.perform(.attach(row)) }, end: { model.confirmEnd(row) })
                    }
                }.padding(.horizontal, 8).padding(.bottom, 8)
                if scrollsActions {
                    terminalActions
                }
            }.frame(maxWidth: .infinity, maxHeight: .infinity)

            if !scrollsActions {
                terminalActions
            }
        }
        .foregroundColor(palette.ink).background(palette.surface)
        .frame(width: 392, height: height)
    }

    private var scrollsActions: Bool { height < (controlsVisible ? 378 : 310) }

    private var terminalActions: some View {
        VStack(spacing: 9) {
            HStack(spacing: 10) {
                Menu {
                    Button("All sessions ↗") { model.perform(.all) }
                    Button("Open session ↗") { model.perform(.open) }
                    Button("Resume ↗") { model.perform(.resume) }
                } label: {
                    Label("Terminal actions", systemImage: "terminal")
                }.menuStyle(.borderlessButton).fixedSize()
                    .help("Open commands in a new Terminal window")
                Spacer(minLength: 0)
                if !model.unavailableHosts.isEmpty {
                    Button { showingHosts.toggle() } label: {
                        HStack(spacing: 4) {
                            Text("\(model.unavailableHosts.count) host\(model.unavailableHosts.count == 1 ? "" : "s") unavailable")
                            Image(systemName: "chevron.down")
                        }
                    }.buttonStyle(.plain).popover(isPresented: $showingHosts) {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(model.unavailableHosts, id: \.self) { Text($0) }
                        }.font(.body).foregroundStyle(.primary).padding(12)
                    }
                }
                Button { showingLegend.toggle() } label: { Image(systemName: "questionmark.circle") }
                    .buttonStyle(.plain).accessibilityLabel("Marker legend")
                    .popover(isPresented: $showingLegend) {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("○  Detached")
                            Text("●  Attached")
                            Text("↻  Work in progress")
                            Text("#  Pull request")
                        }.font(.body).foregroundStyle(.primary).padding(12)
                    }
            }
            HStack {
                Text(model.cacheLabel).lineLimit(1).help(model.notice ?? "Cached session discovery")
                Spacer()
                Button(model.refreshing ? "Refreshing…" : "Refresh now") { model.refreshNow() }
                    .buttonStyle(.plain).foregroundColor(palette.ink)
                    .modifier(KeyboardFocus(palette: palette)).disabled(model.refreshing)
            }
        }.font(.system(size: 11)).foregroundColor(palette.muted)
            .padding(.horizontal, 14).padding(.vertical, 11)
            .overlay(alignment: .top) { Rectangle().fill(palette.line).frame(height: 1) }
    }
}

private enum SessionSort: Hashable { case source, turn, session }

private struct SessionEntry: View {
    let row: SessionRow
    let palette: Slate
    let open: () -> Void
    let end: () -> Void
    @State private var hovering = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Button(action: open) {
                    HStack(spacing: 7) {
                        agentIcon
                        Text(row.slot).font(.system(size: 14, weight: .bold, design: .monospaced))
                        if row.inProgress {
                            Text("↻").font(.system(size: 14, weight: .medium))
                                .foregroundColor(palette.mark).help("Work in progress")
                                .accessibilityLabel("Work in progress")
                        }
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).modifier(KeyboardFocus(palette: palette))
                    .disabled(!row.canTarget)
                    .help("Open \(row.slot) in a new Terminal window")
                Spacer(minLength: 2)
                ForEach(row.pullRequests, id: \.number) { pullRequest in
                    if let url = pullRequest.url {
                        Link(destination: url) { pullRequestLabel(pullRequest.number, state: pullRequest.state) }
                            .modifier(KeyboardFocus(palette: palette))
                            .help("PR #\(pullRequest.number), \(pullRequest.state)")
                    } else {
                        pullRequestLabel(pullRequest.number, state: pullRequest.state)
                            .help("PR #\(pullRequest.number), \(pullRequest.state)")
                    }
                }
                Button(action: end) {
                    Image(systemName: "xmark").font(.system(size: 10, weight: .medium))
                        .frame(width: 18, height: 20)
                }.buttonStyle(.plain).modifier(KeyboardFocus(palette: palette))
                    .foregroundColor(palette.muted).disabled(!row.canTarget)
                    .accessibilityLabel("End \(row.slot) on \(row.hostLabel)")
                    .help("End session; saved history and worktree are preserved")
            }
            Button(action: open) {
                HStack(alignment: .top, spacing: 4) {
                    Text("○").font(.system(size: 13, design: .monospaced))
                        .foregroundColor(palette.muted).help("Detached")
                        .accessibilityLabel("Detached")
                    Text(row.title).font(.system(size: 13, weight: .medium))
                        .lineLimit(2).multilineTextAlignment(.leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Image(systemName: "arrow.up.right").font(.system(size: 10))
                        .foregroundColor(palette.muted).opacity(hovering ? 1 : 0)
                        .accessibilityHidden(true)
                }.padding(.leading, 23).contentShape(Rectangle())
            }.buttonStyle(.plain).modifier(KeyboardFocus(palette: palette))
                .disabled(!row.canTarget)
                .help(row.title)
                .accessibilityLabel("Open \(row.title), \(row.slot), \(row.hostLabel) in a new Terminal window")
        }.padding(.horizontal, 8).padding(.vertical, 10)
            .foregroundColor(palette.ink)
            .background(hovering ? palette.raised : Color.clear, in: RoundedRectangle(cornerRadius: 4))
            .overlay(alignment: .bottom) { Rectangle().fill(palette.line.opacity(0.45)).frame(height: 0.5) }
            .onHover { hovering = $0 }
    }

    @ViewBuilder private var agentIcon: some View {
        if let agent = row.agent?.lowercased(),
           let resource = agent.contains("claude") ? "agent-claude" : agent.contains("codex") ? "agent-codex" : nil,
           let url = Bundle.main.url(forResource: resource, withExtension: "png"),
           let image = NSImage(contentsOf: url) {
            Image(nsImage: image).renderingMode(.template).resizable().scaledToFit()
                .frame(width: 16, height: 16).foregroundColor(palette.muted)
                .help(agent.contains("claude") ? "Claude" : "ChatGPT / Codex")
                .accessibilityLabel(agent.contains("claude") ? "Claude" : "ChatGPT / Codex")
        } else {
            Image(systemName: "terminal").font(.system(size: 12))
                .frame(width: 16, height: 16).foregroundColor(palette.muted)
                .help(row.agent ?? "Terminal").accessibilityLabel(row.agent ?? "Terminal")
        }
    }

    private func pullRequestLabel(_ number: Int, state: String) -> some View {
        HStack(spacing: 3) {
            Path { path in
                path.addEllipse(in: CGRect(x: 1, y: 1, width: 4, height: 4))
                path.addEllipse(in: CGRect(x: 1, y: 9, width: 4, height: 4))
                path.move(to: CGPoint(x: 3, y: 5))
                path.addLine(to: CGPoint(x: 3, y: 9))
                if state.lowercased() == "merged" {
                    path.addEllipse(in: CGRect(x: 9, y: 1, width: 4, height: 4))
                    path.move(to: CGPoint(x: 11, y: 5))
                    path.addQuadCurve(to: CGPoint(x: 3, y: 9), control: CGPoint(x: 11, y: 9))
                } else {
                    path.addEllipse(in: CGRect(x: 9, y: 9, width: 4, height: 4))
                    path.move(to: CGPoint(x: 11, y: 9))
                    path.addLine(to: CGPoint(x: 11, y: 5))
                    path.addQuadCurve(to: CGPoint(x: 7, y: 3), control: CGPoint(x: 11, y: 3))
                    path.move(to: CGPoint(x: 9, y: 1))
                    path.addLine(to: CGPoint(x: 7, y: 3))
                    path.addLine(to: CGPoint(x: 9, y: 5))
                }
            }.stroke(palette.pullRequestColor(state), lineWidth: 1.2).frame(width: 14, height: 14)
            Text("#\(number)").font(.system(size: 11, design: .monospaced))
        }.foregroundColor(palette.muted)
    }
}

private struct KeyboardFocus: ViewModifier {
    let palette: Slate
    @FocusState private var focused: Bool
    func body(content: Content) -> some View {
        content.focused($focused)
            .overlay {
                if focused {
                    RoundedRectangle(cornerRadius: 6).stroke(palette.mark, lineWidth: 2)
                        .allowsHitTesting(false)
                }
            }
    }
}

func foxImage() -> NSImage? {
    guard let url = Bundle.main.url(forResource: "fox-31", withExtension: "png"),
          let image = NSImage(contentsOf: url) else { return nil }
    image.isTemplate = true
    return image
}
