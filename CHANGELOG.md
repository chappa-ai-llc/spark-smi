# Changelog

All notable changes to SPARK-SMI are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [5.19.2] — 2026-12-30

### Fixed

- **Wi-Fi and virtual machines' network cards no longer read as down.** A link
  that is up but reports no speed showed "down" and hid its traffic. It now
  shows its rates, without a percentage. (#46)
- **A slow node shows up on the cluster page.** The viewer waited 0.75 s for a
  node's sample, so a busy node could read "timeout" for ever. It now waits up
  to 6 s, a node that is off is still known in 2 s, and one slow node no
  longer holds back the others. (#47)
- A 2.5 Gbit/s network card is labelled 2.5G, not 2G. (#46)
- In a container, page 1 lists the virtual network interface instead of
  "no network interfaces detected". (#46)
- PCIE LINKS lists only devices that have a link, and says "not reported"
  rather than "ok" for a link that cannot be read. (#48)
- Panel titles no longer repeat a word ("CPU CPU Cores"), and a slow
  `nvidia-smi` no longer leaves the driver version unknown. (#48)

### Changed

- The package's contact address is now support@chappa.ai.

**Config changes:** Nothing to do.

## [5.19.1] — 2026-12-30

### Fixed

- **`--setup-agent --tls` works where you had copied another node's own
  certificate to `ca.crt`,** the way to trust it before `--trust` came. It
  stopped there, with advice that could not work. The certificate now moves
  to `trusted.crt` and `--cluster` keeps trusting that node on port 8817. (#45)

**Config changes:** Nothing to do. If that node's agent uses another port, run
`spark-smi --trust NODE:PORT` once after `--tls`.

## [5.19.0] — 2026-12-30

### Added

- **Fan speeds on the cluster page.** Page 3 shows each node's fans beside its
  temperature: in the CPU rows, and in each node's title on a big screen. A
  narrower terminal shows the fastest fan only, and below about 115 columns
  none. More than 8 nodes at normal size show no fans. (#44)

**Config changes:** Nothing to do. A node shows its fans once its agent is
5.18 or later.

## [5.18.1] — 2026-12-30

### Fixed

- **The CPU temperature is the CPU's.** On a DGX Spark it was the network
  card's, often well below the CPU's; on other machines it could be a
  drive's. AMD CPUs are now read too. Without a CPU or chip sensor, no
  temperature is shown. Expect higher readings on a Spark. (#42)
- **A graphics card is no longer taken for a shared-memory chip** when it has
  no memory in use or misses a reading. A GB200 shows its own memory. (#43)
- **GPUs no longer disappear where `nvidia-smi` is slow,** as it can be with
  many GPUs or without persistence mode. (#43)
- **Page 4 pairs ports by their real network size,** not only /24. (#43)
- **Page 4's clean-up ends only its own tests,** no longer every `iperf3` and
  `ib_write_bw` you run on those nodes. (#43)

**Config changes:** Nothing to do. If a Grafana alert uses
`cpu_temperature_celsius`, check its threshold.

## [5.18.0] — 2026-12-30

### Added

- **The DGX Spark's fan speeds.** Both fans show in rpm: in the CPU title on
  page 1, and in THERMALS and the GB10's panel on page 2. NVIDIA's tools do
  not report them; the kernel does, and no root is needed. Fans on other
  machines show too, where the kernel reports them. (#40)
- The fan speeds are also in the JSON and CSV output, the Prometheus metrics
  (`fan_speed_rpm`) and the Grafana dashboard. (#40)

**Config changes:** Nothing to do. To graph the fans, import the new Grafana
dashboard file and update the agent on each node.

## [5.17.5] — 2026-12-30

### Fixed

- **At a `y/N` prompt, every key but `y` cancels.** On page 2, `n` and the
  other keys that work on every page left the prompt armed, so a later `y`
  could still change a power limit or clock. On pages 4 and 5 this was true of
  `?` and the page keys. `q` at a prompt now cancels it instead of quitting.
  (#38)
- **Key presses no longer disturb the charts.** Each one took an extra
  sample, which squeezed the time axis and made readings jump. (#39)
- **The refresh interval is exact.** `-n 1` took about 1.25 seconds on a DGX
  Spark, because reading the sensors came on top of the wait. (#39)
- On a terminal too small to draw, only `q` works, so no key acts unseen.

**Config changes:** Nothing to do.

## [5.17.4] — 2026-12-30

### Fixed

- **GB mode covers every size.** After `u`, the short sizes (page 1 at 80
  columns, the dials, the cluster and task pages) stayed in GiB beside
  others in GB. (#37)
- **Page 3's FABRIC total counts the fabric ports only,** as the dials do.
  It added the management port's traffic. The fleet table's FAB columns too.
  (#37)
- With `--cluster`, the footer of pages 1, 2 and 5 offers pages 3 and 4 as
  well. (#37)
- A terminal that is too small says so instead of staying blank, and page 3
  at 80 columns keeps a space before its memory graph. (#37)

**Config changes:** Nothing to do.

## [5.17.3] — 2026-12-30

### Added

- The MEMORY panel's title says how much memory is available to programs.
  (#35)

### Fixed

- **Page 1's memory shares now add up to the total.** "free" also held the
  page cache, which has a share of its own, so the cache counted twice. It
  is now only the memory nothing uses. (#35)
- **Small network and disk rates no longer read as zero.** They step down to
  Mb/s and kb/s, or MB/s and kB/s: a disk writing 1.2 MB/s showed
  `0.00 GB/s`. (#36)

**Config changes:** Nothing to do.

## [5.17.2] — 2026-12-30

### Fixed

- **A node listed by its own address no longer appears twice.** With
  `--cluster` naming the machine you are on by IP address, page 5 showed its
  GPUs once as local and once as another node's. It now counts as this
  machine on every cluster page, and fabric tests run its side directly
  instead of over ssh. (#34)

**Config changes:** Nothing to do.

## [5.17.0] — 2026-12-26

### Added

- **One command shares a node's GPU tasks.** `spark-smi --setup-agent
  --share-tasks` lets the other nodes' page 5 list this node's GPU
  processes, read-only and only for nodes that hold the token. Add
  `--share-args` for command lines too; they can carry passwords. Later runs
  keep the choice, and `--no-share-tasks` stops it. (#33)

### Changed

- When a node does not share its GPU tasks, page 5 shows the command to run
  there. (#33)

**Config changes:** Nothing to do. Sharing stays off until you ask for it.

## [5.16.0] — 2026-12-26

### Added

- **`spark-smi --trust HOST` accepts an agent's own certificate.** For an
  agent whose certificate is self-signed, or from a CA you do not have. It
  shows the names, dates and SHA-256 fingerprint, asks, and saves the
  certificate for `--cluster`. If you already know the fingerprint, add
  `--fingerprint` and it does not ask. It warns when a node shows a
  different certificate from the one you trusted before. A certificate
  counts only for the node you gave, never for another. (#32)
- `--setup-agent --token-from HOST` offers the same when HOST's agent needs
  it. (#32)

### Changed

- Page 3's advice for `tls cert` and `http 403` is now a command with the
  node's name filled in. (#32)

### Fixed

- An empty `~/.config/spark-smi/ca.crt`, left by a copy that failed, no
  longer stops `--cluster` or `--setup-agent --tls`. A damaged one still
  stops them, and the message says what to do. (#32)

**Config changes:** Nothing to do. Certificates you trust go in a new file,
`~/.config/spark-smi/trusted.crt`, which `--cluster` reads as well as the CA
you use now.

## [5.15.0] — 2026-12-26

### Added

- **`spark-smi --setup-agent --tls` encrypts the agent's traffic.** The
  first node makes a small private CA and its own certificate. Every other
  node, with `--token-from`, gets its certificate signed over the same ssh
  connection that copies the token; private keys never leave their node.
  Success is reported only after a checked HTTPS connection. Run it again
  to renew. (#31)
- Page 3 says when an agent's certificate has expired, and what to do. (#31)

### Changed

- `--cluster` also trusts the CA certificate in
  `~/.config/spark-smi/ca.crt`, if there is one, when
  `$SPARK_SMI_TLS_CA_FILE` is not set. (#31)

**Config changes:** Nothing to do. Agents keep serving as they do now until
you run the command with `--tls`. After that, restart open viewers and give
Prometheus `scheme: https` and the CA certificate.

## [5.14.0] — 2026-12-26

### Added

- **One command sets up the agent on a node.** `spark-smi --setup-agent`
  installs the token, the service and the code it runs, starts it, and
  checks that it answers. It works from a pip, pipx or venv install as well
  as the `.deb`. Run it without `sudo`: it says what it will do, asks, and
  calls `sudo` itself. (#30)
- **`--token-from HOST`** copies the shared token from a node that is
  already set up, over ssh, so it need not be pasted. (#30)
- **`spark-smi --remove-agent`** stops the service and keeps it off. (#30)

### Changed

- `--cluster` reads the token from `~/.config/spark-smi/token` when no
  token variable is set. `--serve` still uses only the variables. (#30)
- Page 3's advice for a node with no agent, or one that refuses the token,
  now names the setup command. (#30)

**Config changes:** Nothing to do. A running agent keeps running as it is.
If you installed with pip and used `--setup-agent`, run it again after each
upgrade to update the agent.

## [5.13.1] — 2026-12-24

### Fixed

- **A node whose agent uses TLS now shows up from a plain entry.** Listing
  a TLS agent as `node-1` instead of `https://node-1` used to fail with
  `closed (tls?)`. The viewer now notices that the agent speaks HTTPS and
  moves that node to a checked HTTPS connection by itself. It never moves
  back to plain HTTP. (#28)
- **An unreachable node says what to do.** Page 3 shows a line under each
  node it cannot reach, for example "no agent on port 8817: on that node
  run sudo systemctl enable --now spark-smi" for `refused`. (#28)
- The topology map no longer says "no shared fabric network found" while
  only one node has answered; it says the links show once two nodes
  answer. (#28)
- **Grafana dashboard:** right after an import, the Data source picker was
  blank and every panel said No data. It now starts on Grafana's default
  data source. Disk temperature says why it is empty when no drive reports
  a temperature. (#28)

### Security

- The viewer no longer sends the token in clear text to an agent that
  serves TLS. Before its first token request to a plain entry, it asks the
  agent's health check, which needs no token, which scheme to use. (#28)
- An agent with TLS answers a plain HTTP request with a short "use https"
  reply and nothing else, instead of closing the connection. (#28)

**Config changes:** Nothing to do. An `https://` entry still saves the
viewer one request at start. A node with no agent needs one: put its token
in `/etc/spark-smi/token` and run `sudo systemctl enable --now spark-smi`
there. To use the fixed Grafana dashboard, import its new JSON over the old
one.

## [5.13.0] — 2026-12-04

### Added

- **The `.deb` installs the agent as a service.** Keeping `--serve`
  running used to mean pasting a whole systemd unit by hand. Now put the
  token in `/etc/spark-smi/token` and run `sudo systemctl enable --now
  spark-smi`. The unit is installed but not enabled, and it does not start
  without the token, so it never serves without one. Installing a newer
  `.deb` restarts a running agent onto the new code; removing the package
  stops it. TLS, another port or other options go in a drop-in; the README's
  "Run the agent as a service" section has one for TLS. (#27)

### Security

- The service runs in a tighter sandbox than the old README unit: no
  capabilities, a system call filter, no writable and executable memory,
  only the socket types it uses, and read-only kernel settings and
  cgroups. `systemd-analyze security` rates it 2.1 (OK) on DGX OS 7. On a
  DGX Spark, under every one of these settings that a non-root test can
  apply, the agent read every value an unsandboxed run does.

### Fixed

- The README said a renewed TLS certificate loads with no restart. Under
  systemd that is not so: systemd copies the files in only when the
  service starts. The README now says to restart the service after a
  renewal.

**Config changes:** Nothing to do for most setups. If you wrote
`/etc/systemd/system/spark-smi.service` from an older README, it hides
the packaged unit: delete it, then run `sudo systemctl daemon-reload` and
`sudo systemctl restart spark-smi`.

## [5.12.1] — 2026-12-04

### Security

- **The agent limits how many connections it holds.** Until now anyone who
  could reach `--serve`'s port, token or not, could open thousands of idle
  connections and tie up the node's threads and memory. The agent now holds
  at most 64 connections at once, and 8 from one address; it closes one
  over either limit at once, before any TLS handshake. A viewer or a
  Prometheus scrape uses one connection at a time, so normal use never
  meets the limits. `--serve-verbose` logs each refusal. (#26)

**Config changes:** Nothing to do.

## [5.12.0] — 2026-12-03

### Security

- **The agent can serve HTTPS.** Until now `--serve` answered over plain
  HTTP, so the shared token and the samples crossed the network in clear
  text. Give it a certificate and key in `$SPARK_SMI_TLS_CERT_FILE` and
  `$SPARK_SMI_TLS_KEY_FILE` and it serves TLS 1.2 or later. Name agents
  `https://node-1` in `--cluster`; the certificate is always checked,
  against the system's CAs or your own CA in `$SPARK_SMI_TLS_CA_FILE`.
  Prometheus and Alloy scrape it with `scheme: https`. A renewed
  certificate loads within a minute, with no restart. Where both ends have
  OpenSSL 3.5 or later, TLS 1.3 uses the hybrid post-quantum key exchange
  X25519MLKEM768 by itself; a test checks it. Page 3 names TLS failures
  (`tls cert`, `tls name`, `not tls`). (#25)
- An agent with a token but no TLS now warns at start that the token
  crosses the network in clear text.
- A connection that sits idle is closed after 30 seconds, so a client that
  connects and sends nothing no longer holds a thread forever.
- `--cluster` no longer follows a redirect from an agent, which could have
  carried the token to another address. A redirect shows as `http 30x`.

**Config changes:** Nothing to do; plain `host` entries and agents
without the new variables stay on HTTP. To turn TLS on, see the README's
"TLS" section.

## [5.11.0] — 2026-12-02

### Added

- **A ready-made Grafana dashboard.** Import `spark-smi-grafana.json` into
  Grafana and the Prometheus metrics show as panels: CPU per core type and
  per core, memory, each GPU (load, temperature, power against its limit,
  clocks, memory, fan, PCIe, throttle reasons), network per port, disks,
  thermal sensors and the spbm power rails. Pick nodes by their spark-smi
  name and GPUs at the top; the data source is a picker too, so the file
  imports on any Grafana without edits. Each GitHub release carries the
  file. The README now walks from a systemd service on each Spark to a
  Prometheus or Grafana Alloy scrape to the import. A test fails when the
  dashboard queries a metric spark-smi does not export, or when a new
  metric has no panel. (#24)

**Config changes:** Nothing to do. To keep the agent running for
Prometheus, the README's "Grafana dashboard" section gives an optional
systemd unit.

## [5.10.1] — 2026-12-02

### Fixed

- **Page 2's knob keys no longer reach knobs you cannot see.** On a short
  terminal, page 2 leaves out rail rows, the POWER RAILS panel or a lower
  GPU panel. `P`, `C`, `M`, `R`, `X` and `tab` could still pick those
  knobs, so a limit could be stepped while it was drawn nowhere. The keys
  now reach only what the page draws. A focus whose knob a resize hides is
  cancelled, and the footer offers only keys that do something. (#23)

**Config changes:** Nothing to do.

## [5.10.0] — 2026-12-02

### Added

- **A CSV log for spreadsheets and scripts.** `spark-smi --csv run.csv`
  writes one row per refresh (`-n`) until Ctrl-C: a UTC timestamp, then
  every series `/metrics` has, as columns such as
  `gpu_power_watts[gpu=0]`, in the same units. Leave out the file name
  for standard output. Appending to an existing log keeps its columns, so
  a restart does not start a second table, and `--csv` refuses a file
  that is not one of its logs. (#22)

**Config changes:** Nothing to do.

## [5.9.0] — 2026-12-02

### Added

- **Prometheus metrics, for Grafana dashboards and alerts.** The agent
  (`--serve`) now also answers `GET /metrics` in Prometheus text format:
  CPU clusters and cores, memory, each GPU (load, temperature, power and
  limit, memory, clocks, fan, PCIe, throttle reasons), each network port,
  disks, every temperature sensor and the spbm power rails. It needs the
  same token as `/sample`, and accepts it as `Authorization: Bearer`,
  which is what Prometheus sends from a `credentials_file`. Without an
  agent, `spark-smi --metrics` prints one sample for node_exporter's
  textfile collector. A missing sensor exports nothing, never a 0.
  Process names and command lines are never exported. The README has a
  scrape config and the list of metrics.

### Security

- The agent compares the token as bytes, so a header with non-ASCII
  characters gets 403 instead of an error. Its responses now carry
  `Cache-Control: no-store`.

**Config changes:** Nothing to do. To scrape with Prometheus, add the
scrape job from the README's "Prometheus and Grafana" section, with the
agents' token in its `credentials_file`.

## [5.8.1] — 2026-12-02

### Fixed

- **Page 2 no longer runs off a short terminal.** On a node with two GPUs,
  four NIC ports and the spbm driver, a terminal shorter than about 38 rows
  cut off the bottom of page 2, footer included. Now, as rows run out, the
  GPU panels drop their STATE and PROCS rows (and THROTTLE while nothing
  throttles), then PCIE LINKS goes, then THERMALS and NVME SMART, and last
  whole panels from the bottom. A row names what was left out. The rows
  that hold the power and clock knobs always stay. (#20)

**Config changes:** Nothing to do.

## [5.8.0] — 2026-12-02

### Added

- **The dense layout fills a tall screen.** On a tall terminal the `dense`
  preset (`L` on page 1) used to leave the bottom of a column empty: about
  18 of 67 rows on a DGX Spark at 240×67. Those rows now hold a HISTORY
  panel with charts and axes for each GPU's load, each CPU cluster,
  memory, each GPU's power and the system's input power. It shows as many
  as fit, spread over both columns with each chart shown once, and it
  follows the `+`/`-` history span. (#19)
- A README picture of the dense layout.

### Fixed

- In the dense layout, a panel trimmed to fit could put its bottom border
  on the footer row. It now always ends above it.

**Config changes:** Nothing to do.

## [5.7.1] — 2026-12-02

### Added

- **A Debian package for DGX OS, Ubuntu and Debian.** A fresh DGX Spark
  refuses `pip install spark-smi` (its Python is "externally managed"), and
  `--break-system-packages` leaves the command in `~/.local/bin`, off the
  `PATH` until the next login. Each release now also attaches
  `spark-smi_<version>_all.deb`: `sudo apt install ./spark-smi_5.7.1_all.deb`
  puts `spark-smi` in `/usr/bin` for every user, uses the system's
  `python3-psutil`, and needs no pip. Its SHA-256 is in the release notes.
  Built by `deploy/debpkg.py` from the same wheel that goes to PyPI.
- The README opens with the install command for a DGX Spark.

### Fixed

- **The `?` help no longer cuts off on a small terminal.** On 80×24 it
  showed the global keys and pages 1 and 2, then stopped, with nothing to
  say the list went on. Now the current page's keys come right after the
  global ones, and when the list does not fit it scrolls: ↑/↓, PgUp/PgDn,
  Home/End, with "▲ N more" and "▼ N more" rows. Any other key still closes
  it, and resizing the terminal redraws it instead of closing it
  ([#16](https://github.com/chappa-ai-llc/spark-smi/issues/16)).
- Three help lines were cut at the column edge; they now wrap.

**Config changes:** Nothing to do.

## [5.7.0] — 2026-11-26

Layout presets ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14), step 5, the last).

### Added

- **`L` layout presets** for the big layouts (`--preset`): **auto**;
  **graphs** (no dial strip on pages 1 and 3); **dials** (bigger dials,
  every one shown, on two rows when needed); **dense** (page 1: today's
  panels in two columns, page 2's sensor panels beside page 1's).
- **`v` page 3 views** (`--view`): **map+graphs**, **map** (the map with the
  heat grid beneath) and **heat** (the heat grid alone, rows up to three
  lines tall).
- **Pinned dials**: a `"dials"` list in `settings.json` picks page 1's dials
  and their order (`cpu`, `memory`, `gpuN.util`, `gpuN.power`,
  `system.power`, `fabric`, `hottest`, `disk.temp`, `disk.used`).
- Both new choices are remembered with the others.

### Fixed

- A `settings.json` that is not valid JSON was read as empty, and the next
  `g` or `+`/`-` press wrote over it. Now it is never written over; the
  monitor runs on defaults and says why in the footer (on stderr in
  snapshot mode). An unknown value falls back to its default the same way.

### Decided

- The layout file proposed for step 5 is the existing `settings.json`, not
  a new `layout.toml`: JSON needs nothing beyond the standard library, and
  `tomllib` would have meant Python 3.11 or newer.

## [5.6.0] — 2026-11-26

Other nodes' GPU tasks on page 5 ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14), step 4).

### Added

- **Other nodes' GPU processes on page 5.** In cluster mode, page 5 lists
  this machine's processes, then each other node's under rows such as
  `node-2 · GPU 0`. They are read-only: `e`, `k` and `Enter` say so and do
  nothing. A node that shares nothing gets one line saying why (not
  shared, an agent too old, or no answer). The filter matches node names.
- **`--share-tasks`** (with `--serve` or `--json`): the agent adds its GPU
  processes to its sample, without command lines, working folders,
  environment or session handles. Off by default. `--serve` refuses it
  without the shared token.
- **`--share-args`** (with `--share-tasks`): command lines too.

### Changed

- `--page 3`, `4` and `5` snapshots in cluster mode poll the other nodes
  after `--warmup`, so no node reads as stale.

### Security

- Snapshot output and `--shot` pictures replace control characters with
  `?` ([#18](https://github.com/chappa-ai-llc/spark-smi/issues/18)). A
  string from another node's sample, such as a process or GPU name, could
  otherwise reach the viewer's terminal as an escape sequence.

## [5.5.1] — 2026-11-26

### Fixed

- The normal page 2 fits a short terminal
  ([#17](https://github.com/chappa-ai-llc/spark-smi/issues/17)). It used to
  run past the bottom at 200 × 45 on a node with two GPUs and many
  sensors. THERMALS now gets the rows the other panels leave: more sensors
  per row first, then without the duplicate zones, then without bars. Then
  PCIE LINKS lists only links below full speed and counts the rest, then
  POWER RAILS shows only the main rails. If it is still too tall, a last line says how
  many sensors are hidden. A tall terminal looks as before.

## [5.5.0] — 2026-11-25

Page 4 on big screens ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14)).

### Added

- **Big-screen page 4** (200+ columns, 45+ rows, 2+ cluster members):
  FABRIC TEST across the top; the per-rail BANDWIDTH chart as tall as the
  page allows, beside RAILS and FABRIC NOW (every node's fabric traffic in
  and out over the history window); the all-pairs MATRIX beside RUN
  HISTORY (the newest results, newest first). The page fills the terminal
  exactly. Smaller terminals and terminals without braille keep the normal
  page 4. Runs stay behind the same confirm.

### Changed

- Page 4's footer shows the `c`, `g` and `+`/`-` settings toasts, as the
  other pages do.

## [5.4.0] — 2026-11-25

Page 2 on big screens ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14)).

### Added

- **Big-screen page 2** (200+ columns, 45+ rows): one column per GPU with
  the normal detail (knobs included) and charts for SM clock, power against
  its limit, temperature and PCIe in/out; the per-PF NIC table beside
  PORTS, a mirrored in/out chart per physical port and a CONGESTION chart
  (CNP and ECN marks per second); THERMALS as a heat grid with one row per
  sensor; POWER RAILS with a wall-power chart, PCIE LINKS and NVME SMART.
  The page fills the terminal exactly; `g` and `+`/`-` work as on the other
  big pages. Smaller terminals, a remote drilldown and terminals without
  braille keep the normal page 2.
- spark-smi keeps up to an hour of each GPU's SM clock, temperature and
  PCIe traffic, and of each PF's traffic and congestion counters, in memory
  for these charts. It never goes over the network.

## [5.3.0] — 2026-11-25

Page 3 for ultrawide and 4K screens ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14)).

### Added

- **Up to 16 nodes** on the big page 3 (was 8). Node columns go in the
  fewest rows, up to four, that keep each column wide enough for its
  charts; a short last row gets wider columns.
- **Memory and HOTTEST charts** in each node column when the terminal has
  room (HOTTEST is the hottest of the node's CPU, GPUs and NIC).
- **Up to three GPU processes** per node column instead of one.
- **HEAT grid levels**: on a taller terminal the GPU UTIL grid becomes HEAT
  and adds a row per node for fabric use (as a % of link speed), then one
  for CPU.

### Fixed

- A node with two or more GPUs paid double for every row of GPU chart, so
  on a 380 × 75 terminal the memory and HOTTEST charts never opened for any
  node. A node's GPU chart height is now split among its GPUs.

## [5.2.0] — 2026-11-25

Page 3 on big screens ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14), step 3).

### Added

- **Big-screen page 3** (cluster mode, 200+ columns, 45+ rows, up to 8
  nodes): a CLUSTER dial strip (GPU average, slowest GPU, power, memory,
  fabric, hottest sensor, agents answering, fullest disk), the TOPOLOGY map
  at the largest size that leaves the charts room, a column per node
  charting each GPU, CPU, node power and fabric in/out on one time axis with
  its busiest GPU process, and a GPU UTIL heat grid with one row per GPU.
  The page fills the terminal exactly; `g` and `+`/`-` work as on pages 1
  and 5. Smaller terminals, more than 8 nodes, and terminals without
  braille keep the normal page 3.
- **Cluster history kept by the viewer**: up to an hour per node, filled
  from its own polls and never sent over the network. A failed poll leaves
  a gap rather than squeezing time. Until the viewer has more than a minute,
  the charts use the minute each node's sample already carries.
- `←` / `→` select a node on page 3, as `↑` / `↓` do.

## [5.1.0] — 2026-11-25

Page 5 becomes a fuller GPU task manager ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14), step 2).

### Added

- **Per-process GPU use.** Page 5 shows each process's own SM %, and its
  encoder and decoder %, where the driver reports them per process (NVML's
  process utilization: verified on an RTX 3090 and, under load, on the
  GB10). A GPU that cannot report them gets no such column.
- **PROCESS detail pane** for the selected process: full command line,
  session, user and parent, start time and threads, working folder, the
  GPU-selection variables (`CUDA_VISIBLE_DEVICES`, `NVIDIA_VISIBLE_DEVICES`,
  `CUDA_DEVICE_ORDER`, `NCCL_IB_HCA`, `NCCL_SOCKET_IFNAME`; no other variable
  is read out), the GPU and RDMA device files it holds open, and charts of
  its SM, GPU memory and CPU.
- **History per process**, kept in memory from start-up on every page and
  never sent over the network: a two-minute SM sparkline column on wide
  terminals, and the detail pane's charts.
- **RECENTLY ENDED**: the last hour of processes that left a GPU, with run
  time and peak SM and memory.
- **Sort, flat view and filter**: `s` sorts by GPU memory, SM, CPU, run time
  or PID; `f` switches between the session tree and one flat list per GPU;
  `/` filters by PID, name, command line, user or session.
- **Big-screen page 5** (200+ columns, 45+ rows): a card per GPU charting SM
  by process and GPU memory by process (stacked), the tree with sparklines,
  and the detail pane with its charts. `g` and `+`/`-` work as on page 1.

### Fixed

- The GB10's processes were missing from the sample (`--json` and the
  `--serve` agent's `procs`): NVML has no memory figure for unified memory,
  and that refusal skipped the process query too. The list is now read on
  its own.
- Page 4's "GPU jobs active" warning no longer counts the desktop's own
  processes (Xorg, gnome-shell and the like) as a job.

## [5.0.1] — 2026-11-25

### Added

- `-V`, `--version` print `spark-smi X.Y.Z` and exit
  ([#15](https://github.com/chappa-ai-llc/spark-smi/issues/15)).

### Fixed

- An unknown option or a stray word on the command line is no longer
  skipped in silence: spark-smi names it in one line and exits 1, so a typo
  such as `--cluser` can't quietly run another mode
  ([#15](https://github.com/chappa-ai-llc/spark-smi/issues/15)).

## [5.0.0] — 2026-11-25

Page 1 uses the whole screen on big terminals ([#14](https://github.com/chappa-ai-llc/spark-smi/issues/14)).

### Added

- **Big-screen page 1.** On a terminal of 200 columns and 45 rows or more,
  page 1 no longer stops at 160 columns. It opens with a strip of dials
  (CPU, memory, each GPU's utilization and power, system power, fabric,
  the hottest sensor and disk, disk use), puts CPU+MEMORY beside the GPUs,
  and runs NETWORK+STORAGE across the full width. Every chart has a value
  axis and a time axis, and charts grow until the page fills the terminal.
- At 300 columns or more, a **POWER & THERMAL** column (every power rail
  and temperature sensor, each with its history) and a **per-core heatmap**
  under the CPU charts. The heatmap lists every core or none, wrapping into
  side-by-side columns when the column is short.
- **History windows:** the big layouts chart the last 5 minutes (10 at 300+
  columns). `+` and `-` step through 1, 5, 10, 30 minutes and 1 hour.
  spark-smi keeps up to an hour of history in memory.
- **`g`** cycles page 1's graph size: auto, large (a one-column big layout
  on 120-199 column terminals) and compact (the normal page everywhere).
- `--graphs MODE` and `--history SPAN` set the same from the command line.
  The last `g` and `+`/`-` choice is remembered in
  `~/.config/spark-smi/settings.json`.

### Changed

- The cluster wire format is unchanged: a node's sample still carries one
  minute of history per series. The longer history stays on the machine
  that draws it.
- `--shot` without ROWS keeps drawing the normal page; give `--size
  COLSxROWS` with 200+ columns and 45+ rows for a big-screen picture.

### Fixed

- README's Roadmap listed multi-node support as not done; cluster mode
  shipped in 4.0.0.

## [4.4.0] — 2026-11-24

Page 3 fills the screen, and draws the cluster.

### Added

- **TOPOLOGY map on page 3:** when the terminal has rows to spare, a map
  opens above the sections. Each node is a box (GPU, CPU and memory use,
  hottest sensor, power). Each fabric link is a line with its live traffic
  each way. Its weight and colour follow load. Links are found from the
  nodes' RDMA port networks: a network two nodes share is a cable, one that
  three or more share is a switch, drawn as a bus. Two directly cabled
  nodes show one line per rail. Other links route along tracks beneath the
  boxes. A node that stops answering keeps its lines, dimmed. The selected
  node is highlighted on the map too.
- Each node's sample now carries its RDMA ports' IPv4 prefix (`nic_pf`
  `prefix`) and a memory-use history (`mem.history`). A node on an older
  version still works on the map; its ports are read as /24.

### Changed

- Page 3's bars widen with the terminal (11 to 24 cells), and the CPU,
  MEMORY and GPU history graphs start in one column and run to the right
  edge instead of stopping at 20 cells. The MEMORY rows gained a graph.

## [4.3.1] — 2026-11-24

### Fixed

- Footers name page 5 where its key works: pages 1 and 2 (`1 2 5 page`),
  page 3, a node drilldown, and page 4 (`1-5 page`).
- `--shot` and the `S` key draw page 4's `◂ ▸` mode arrows as shapes, so
  pictures don't show empty boxes where the font lacks them.

### Changed

- README: a page-4 screenshot (two Sparks, 10-second all-pairs sweep, about
  55 Gb/s per rail at 2.5 µs) (#9).

## [4.3.0] — 2026-11-24

Page 5: a GPU task manager.

### Added

- **Page 5 — GPU tasks** (`5`, `--page 5`): every process holding a GPU
  context as a tree, one root per GPU, grouped by the session it lives in
  (tmux pane, screen, docker container, systemd unit, ssh login, terminal),
  with orphaned processes flagged. Live mode adds `Enter`/`o` to open the
  session (tmux/screen attach, journal or docker log tail), `e` to end a
  process or session through its own manager, `k` to kill it, and `a` to
  also list bare `/dev/nvidia*` holders. Ending anything asks `y`/`N`
  first; any other key cancels. Snapshot mode is read-only, and page 5
  always shows the local machine, also in cluster mode (#4).
- Unit tests for page 5's session grouping, tree order and confirm gate.
- README: a page-5 screenshot. `--shot` draws page 5's `▾` GPU markers as
  shapes, like the other markers, so pictures don't depend on the font.

### Fixed

- `--size COLS` without ROWS and without `--shot` crashed with a
  `TypeError`; the picture now keeps the terminal's height (#12).
- `?` opens the help overlay on every page; the README listed pages 1 and
  2 only.
- `--ascii` left box-drawing and block glyphs in the header (the `│`
  separators and the `▌1▐` page tab) and on page 4's chart axis; they now
  switch to `|`, `[1]` and `+` with the frames.

### Changed

- README images re-captured with spark-smi 4.2.0 (mirrored history, graded
  graphs, measured nord theme): the demo and resize GIFs and the page 1, 2
  and 3 screenshots, pages 1 and 2 written by `--shot`, page 3 by the `S`
  key.

## [4.2.0] — 2026-11-24

A visual upgrade: mirrored traffic history, graded graphs, themes measured
for contrast on dark and light terminals, and built-in SVG screenshots.

### Added

- `--shot FILE.svg` writes a page as an SVG picture instead of printing it:
  the complete page at any width (`--size COLS[xROWS]`), with frames, bars
  and braille graphs drawn as shapes so they line up in any viewer, and text
  left selectable. `--warmup SECS` samples first so history graphs have
  data. In live mode, `S` saves the current screen to the current folder.
  Standard library only; a page is about 20-45 KB. Idea from tuios's
  screenshot export (MIT, ideas only, no code copied).
- Themes readable on light terminals. spark-smi asks the terminal for its
  background (OSC 11, then `$COLORFGBG`) or takes `--background
  dark|light` / `$SPARK_SMI_BACKGROUND`, and measures the theme against it.
- `--theme terminal` draws with the terminal's own 16 colours.

- Mirrored traffic history on page 1: when the terminal has rows to spare,
  each NETWORK port shows download rising above a baseline and upload
  hanging below it, each half scaled to its own recent peak (never below 1%
  of the link), with the current rate, peak and average beside it. STORAGE
  rows do the same for reads and writes. Short terminals keep one-line
  rows. Idea from tuios's mirrored chart, which credits iptop (both MIT;
  ideas only, no code copied).
- History graphs are graded: each cell brightens with its value in five
  steps mixed from the theme's graph colour, and the window's peak is
  printed beside the graph. Idea from tuios's chart library (MIT, ideas
  only, no code copied).

### Changed

- History graphs use a fixed 0-100% scale instead of stretching to the
  window's own peak, so an idle 2% line no longer fills the graph like a
  busy one; any activity keeps the bottom dot lit.
- Every theme is measured, not hand-picked: text holds 4.5:1 contrast
  against the background (WCAG AA), graph marks 3:1, and frames and bar
  tracks a quiet 1.3-3:1 band. Frames now have their own colour (each
  theme's old frame colour where it already fit), so dim text no longer
  shares it and is easier to read; a few too-dark colours (such as nord's
  red) are a little brighter. A unit test holds every theme to the floors.
  Live mode no longer dims colours a 256-colour terminal shows exactly.
  Idea from tuios's measured palettes (MIT, ideas only, no code copied).

## [4.1.1] — 2026-11-24

TCP and RDMA on one port at the same time now read as their sum.

### Fixed

- Network rates count mixed kernel and RDMA traffic in full. Where a NIC
  reports the IEEE 802.3 MAC byte counters (mlx5 does, on Linux 5.13 or
  later), each physical port's rate comes from them, read over ethtool
  netlink with no root and no subprocess. They count every frame on the
  wire, so TCP and RDMA on one port add up instead of showing the larger of
  the two: on a DGX Spark, 49 Gb/s of iperf3 plus 61 Gb/s of `ib_write_bw`
  now reads 112 Gb/s, not about 60. PFs that share one physical port read
  the same counter and count once. The per-netdev rule stays the floor and
  the fallback. Page 2's per-PF rows use the port counter only where a port
  has a single PF. The NETWORK caption reads **port counters, RDMA +
  kernel** when every RDMA-backed port has them (#11).

### Changed

- README images re-captured with spark-smi 4.1.0 and placeholder node names
  (`--node-name`), so none shows a real host name: the demo and resize GIFs
  and the page 1, 2 and 3 screenshots (#9). The page 4 and three-node
  screenshots are removed until they can be re-captured the same way; their
  descriptions stay.

## [4.1.0] — 2026-11-24

A display name in place of the hostname, so shared screenshots need not show
real host names.

### Added

- `--node-name NAME` and `$SPARK_SMI_NODE_NAME` show NAME instead of the
  machine's hostname in page 1's header, in the `node` field of `--json` and
  `--serve`'s `/sample` and `/healthz`, and so on every node's row on pages 3
  and 4. The flag wins over the variable; with neither, the hostname shows as
  before. A name is 1-63 letters, digits, `-` or `_`; anything else stops
  spark-smi with the reason. The cluster list, local-node detection and
  fabric-test connections keep using real host names (#9).

### Fixed

- `--help` lists page 3 under `--page`, as the README already did.
- The README's HCA-counter section said an RDMA run reads low or zero where
  the HCA counters read 0. Measured since: on that build they count RDMA
  exactly and only miss kernel traffic, so page 4's RDMA tests are right.
  Mixed TCP + RDMA on one port reads as the larger of the two (#11).

## [4.0.4] — 2026-11-24

A fix for network rates that read 0 on some DGX Spark builds.

### Fixed

- NETWORK (page 1), FABRIC (page 3) and the per-port rates (page 2) read
  `0 Mb/s` during real traffic where the driver leaves every HCA port counter
  at 0 (seen with kernel `7.0.0-1025-nvidia` and ConnectX-7 firmware 28.50).
  Each direction now takes the larger of the HCA and kernel netdev deltas, so
  TCP traffic always shows, and RDMA still counts where the HCA counters work
  (#10).

### Changed

- While no HCA counter has moved, page 1's NETWORK caption reads "HCA
  counters read 0, kernel traffic only" instead of claiming RDMA is counted.
- Page 2's per-port columns are named `RX` and `TX` (were `RDMA RX` and
  `RDMA TX`), since they now show port traffic of either kind.
- The README's counter section names the right directory
  (`ports/<n>/counters/`, not `hw_counters/`).

## [4.0.3] — 2026-11-24

A documentation release.

### Changed

- The README's cluster and fabric-test examples, and the code comments, use
  placeholder host names (`node-1`, `example.com`) and a placeholder address.
- The release docs and scripts describe the tag-driven release runner in
  general terms.

## [4.0.2] — 2026-11-24

A hardening release: the cluster shared secret can come from a file.

### Added

- `$SPARK_SMI_TOKEN_FILE` names a file holding the `--serve`/`--cluster`
  shared secret, such as a Docker secret under `/run/secrets` or a systemd
  `LoadCredential` file. Trailing whitespace is stripped (#8).

### Changed

- `--serve` and `--cluster` refuse to start when `$SPARK_SMI_TOKEN_FILE` is
  set but unreadable or empty, or when both token variables are set, instead
  of running without the token. `$SPARK_SMI_TOKEN` still works; `--serve`
  then suggests moving the token to a file (#8).

## [4.0.1] — 2026-11-21

A maintenance release: a tag on `main` now publishes the release, and the
license and dependency metadata are corrected.

### Added

- `deploy/release.sh`: publishes a tagged release to PyPI and GitHub, with its
  build tools pinned by hash. A release runner calls it on each `vX.Y.Z` tag.
  It uploads with the standard library rather than `twine`, so it runs where
  native extensions cannot load (#6).

### Changed

- `requirements.txt` pins psutil 7.2.2 and nvidia-ml-py 13.615.71 by hash,
  generated from the new `requirements.in`, so advisory scanners can check
  them (#5). `pip install spark-smi` still takes the newest versions.
- Package metadata declares the license as the SPDX expression `MIT` with
  `license-files`, replacing the license table and classifier that setuptools
  stops accepting in February 2027. Building from source now needs
  setuptools 77 or newer (pip fetches it on its own).

### Fixed

- README: the Python badge said 3.6+; the package requires 3.8+.
- `LICENSE` names its copyright holder, chappa-ai-llc, in place of a
  leftover placeholder (#7).

### Security

- Security pass: no known advisory affects any pinned package, checked
  against OSV.dev on 2026-11-21. That covers the runtime dependencies
  (psutil 7.2.2, nvidia-ml-py 13.615.71) and the release tools (build 1.6.1,
  setuptools 84.2.1, wheel 0.48.0, packaging 26.3, pyproject-hooks 1.3.3).
  No Java anywhere in the package (CVE-2026-114938 does not apply).
- The release tools' lock is renamed `deploy/requirements-release.txt`
  (was `release-requirements.txt`), so the nightly dependency
  scan, which reads `requirements*.txt`, now covers it too.

## [4.0.0] — 2026-08-01

A ground-up rebuild. 3.x was a single-file dashboard written against one
machine; 4.0 is a package that discovers the hardware in front of it and
builds its layout from what actually exists. Same package name, same
`spark-smi` command — `pip install -U spark-smi` and everything 3.x showed
is still there, on page 1.

### Added

- **Four pages** instead of one screen. `1` overview, `2` advanced (per-GPU
  detail, PCIe link state, per-PF RDMA counters, thermals, NVMe SMART, power
  rails), `3` cluster, `4` fabric validation.
- **Cluster mode** — `--serve` turns a node into a read-only sample agent
  (`GET /sample`, `GET /healthz`, optional `$SPARK_SMI_TOKEN`), and
  `--cluster host,host,...` shows every node on one screen: a sections view
  up to 8 nodes, a fleet matrix plus alerts panel beyond that. `↑`/`↓` and
  `Enter` drill into any node. Also `--json` for one sample to stdout.
- **Fabric validation (page 4)** — confirm-gated RDMA bandwidth and latency
  tests between nodes, per rail, in three modes (single pair, all-pairs
  sweep, all-nodes burst). Live braille bandwidth chart, NIC ASIC
  temperature correlated against sustained load, all-pairs
  bandwidth/latency matrix, results persisted to
  `~/.local/share/spark-smi/fabric-tests.jsonl`.
- **Power and clock knobs (page 2)** — GPU power limit, SM/memory clock
  locks, clock reset, persistence mode, and `spbm` board rails
  (`PL1`/`PL2`/`SYSPL1`/`SYSPL2`). Every write is gated behind an explicit
  `y`/`N` confirm that now carries a hardware-write warning; snapshot mode
  can never write.
- **PCIe link monitoring** — every endpoint under `/sys/bus/pci/devices`,
  reporting negotiated generation/width against the slot-effective maximum.
  Flags a GPU stuck at low generation *under load* (a known power-safety
  failure mode) while treating idle downtrain as the normal thing it is.
- **10 color themes** cycled live with `c`, or `--theme <name>` /
  `$SPARK_SMI_THEME`. `--theme list` prints them.
- **High-resolution rendering** — sub-cell eighth-block bars, braille
  charts, and a 256-color palette, each auto-detected with graceful
  fallbacks (`blocks` on framebuffer consoles, `--ascii` for anything else).
- **Density tiers** — the layout re-evaluates every frame against terminal
  width (compact / standard / wide) and degrades by dropping content in a
  defined order when height is short. Resizing is live; no restart.
- **Help overlay** (`?`) documenting every binding, and `-n <secs>` to set
  the refresh rate.

### Changed

- Restructured from a single `_core.py` into a package (`term`,
  `collectors`, `panels`, `pages`, `knobs`, `cluster`, `fabtest`, `app`)
  with one screen-agnostic panel engine shared by the curses and snapshot
  backends.
- **Capability-driven rendering.** Collectors probe support once into a
  `.caps` dict and pages consult it. A sensor that doesn't exist produces no
  row, rather than a misleading `N/A` in a field that looks live — the GB10
  has no fan tachometer, so the field is simply absent there and reappears
  on hardware that has one.
- **Universal hardware detection.** CPU clusters are grouped by real silicon
  type (ARM MIDR, Intel hybrid masks); NICs are named from PCI vendor/device
  IDs with a `pci.ids` lookup and driver-name fallback, and multi-port cards
  group by PCI slot; storage, thermal zones, and hwmon devices are
  enumerated rather than assumed. Unlabeled thermal zones become
  Zone-A/Zone-B/…
- Unified-memory SoCs (GB10) show system RAM in place of GPU memory, marked
  `(Unified)`.
- `requires-python` raised to 3.8 (3.6/3.7 were never tested and the code
  uses 3.7+ APIs).

### Fixed

- **RDMA traffic is now visible.** RoCE/NCCL/GPUDirect bypasses the kernel
  netdev counters that `psutil`, `ifconfig`, and 3.x all read, so a
  saturated fabric link reported near-zero. Rates now come from the HCA's
  own `port_rcv_data`/`port_xmit_data` hardware counters where an RDMA
  device exists.
- `gpu-alloc` summed per-process memory across *all* GPUs, including
  discrete cards that allocate from their own VRAM — an RTX 3090 alongside a
  GB10 reported 122.1 GiB allocated on a 121.7 GiB machine.
- A fabric test starting in live mode blanked the screen: the live chart
  series carried raw sampler tuples where the renderer expected floats, and
  the crash guard swallowed it. Page-4 build failures now render a visible
  one-line error instead of nothing.
- Two hardcoded assumptions from the development cluster: rails per node
  were capped at 4, and the page-4 bandwidth chart scaled against a fixed
  200 Gb/s. Both now come from detected hardware.
- Cluster page: node names were truncated to 10 characters, every GPU row
  printed the node's unified allocation (so a 24 GB card read `alloc
  101.7G`), and the FABRIC title named whichever node's NIC sorted first.
- NIC naming consulted `pci.ids` only for *unknown* vendors, so a known
  vendor with an unlisted device fell through to raw hex
  (`Mellanox 0x1013` instead of `Mellanox ConnectX-4`).
- Mellanox ASIC thermal rows were labeled `cx7` unconditionally, mislabeling
  ConnectX-4/6 hardware.
- CPU frequency read only `/sys/.../cpufreq`, reporting a flat `0.00 GHz` on
  platforms that don't expose it (EPYC under Ubuntu 24.04); falls back to
  `/proc/cpuinfo`.
- The per-GPU PCIe row judged degradation against the device's own maximum
  rather than the slot's, labeling an M.2-fed GPU `(idle downtrain)` while
  the PCIE LINKS panel called the same link `ok`.
- The help overlay omitted page 3 entirely and silently truncated bindings
  on short terminals; it now spills into two columns.
- The header rendered a hardcoded `SPARK-SMI 2.0` regardless of version.
- Off-platform: GPU process names showed the pid twice on Windows, and
  several panels printed Linux-only captions or empty boxes.
- Live mode prints an install hint instead of a traceback when `curses` is
  missing, and terminal resizes no longer crash the draw.

### Security

- The sample agent (`--serve`) is read-only and has no code path to any
  write. `$SPARK_SMI_TOKEN`, when set, is required on `/sample`.
- Knobs are always local-only: drilling into a remote node shows its data
  read-only.

---

## [3.6.0] — 2026-04-19

### Added
- MT2910 200G and Realtek 10G NIC bandwidth monitoring.
- Demo GIF, badges, and hardware table in the README.

### Fixed
- Terminal resize crash in live mode; added a `KEY_RESIZE` handler.
- Restored driver and CUDA version to the footer.

## [3.4.0]

### Fixed
- GB10 power reporting, by reverting to CSV parsing.

## [3.2.0]

- Initial public release.

[5.19.2]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.19.2
[5.19.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.19.1
[5.19.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.19.0
[5.18.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.18.1
[5.18.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.18.0
[5.17.5]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.17.5
[5.17.4]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.17.4
[5.17.3]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.17.3
[5.17.2]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.17.2
[5.17.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.17.0
[5.16.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.16.0
[5.15.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.15.0
[5.14.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.14.0
[5.13.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.13.1
[5.13.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.13.0
[5.12.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.12.1
[5.12.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.12.0
[5.11.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.11.0
[5.10.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.10.1
[5.10.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.10.0
[5.9.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.9.0
[5.8.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.8.1
[5.8.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.8.0
[5.7.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.7.1
[5.7.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.7.0
[5.6.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.6.0
[5.5.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.5.1
[5.5.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.5.0
[5.4.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.4.0
[5.3.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.3.0
[5.2.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.2.0
[5.1.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.1.0
[5.0.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.0.1
[5.0.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v5.0.0
[4.4.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.4.0
[4.3.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.3.1
[4.3.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.3.0
[4.2.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.2.0
[4.1.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.1.1
[4.1.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.1.0
[4.0.4]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.0.4
[4.0.3]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.0.3
[4.0.2]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.0.2
[4.0.1]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.0.1
[4.0.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v4.0.0
[3.6.0]: https://github.com/chappa-ai-llc/spark-smi/releases/tag/v3.6.0
