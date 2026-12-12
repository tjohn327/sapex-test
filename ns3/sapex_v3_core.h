#pragma once

// SAPEX-NG v3.2 Clean-Sheet C++20 Core Library (Zero ns-3 Dependency)
// Shared by Tier-2 ns-3.49 Shootout & Phase 3 Production Module / Parity Suite.
//
// Strict SCION Visibility Guarantee:
//   - Controller sees ONLY inter-AS border interfaces (as_u, if_u, as_v, if_v).
//   - Zero intra-AS router IDs, zero hidden hop counts, zero oracle RTT/capacity.
//   - Explicit progressive enhancement flags: allow_rx_ts, allow_ecn, allow_peer_coop.

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <deque>
#include <limits>
#include <map>
#include <numeric>
#include <set>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace sapex_v3 {

// Cross-language deterministic SplitMix64 PRNG (exact bit-for-bit parity across C++, Go, Python).
struct SplitMix64 {
    uint64_t state = 42;
    explicit SplitMix64(uint64_t seed = 42) noexcept : state(seed) {}
    uint64_t NextU64() noexcept {
        uint64_t z = (state += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    }
    double NextUnit() noexcept {
        return static_cast<double>(NextU64() >> 11) * (1.0 / 9007199254740992.0);
    }
    double Uniform(double lo, double hi) noexcept { return lo + (hi - lo) * NextUnit(); }
    int CoinSign() noexcept { return (NextU64() & 1ULL) ? 1 : -1; }
    void Shuffle(std::vector<int>& v) noexcept {
        for (size_t i = v.size(); i > 1; --i) {
            size_t j = static_cast<size_t>(NextU64() % i);
            std::swap(v[i - 1], v[j]);
        }
    }
};

// ---------------------------------------------------------------------------
// 1. SCION Inter-AS Interface Primitives (Zero Intra-AS Oracle Leakage)
// ---------------------------------------------------------------------------

struct ScionEdge {
    uint32_t as_u = 0;
    uint16_t if_u = 0;
    uint32_t as_v = 0;
    uint16_t if_v = 0;

    bool operator==(const ScionEdge& o) const noexcept {
        return as_u == o.as_u && if_u == o.if_u && as_v == o.as_v && if_v == o.if_v;
    }
    bool operator<(const ScionEdge& o) const noexcept {
        if (as_u != o.as_u) return as_u < o.as_u;
        if (if_u != o.if_u) return if_u < o.if_u;
        if (as_v != o.as_v) return as_v < o.as_v;
        return if_v < o.if_v;
    }
};

inline uint64_t EdgeKey64(const ScionEdge& e) noexcept {
    uint64_t h1 = (static_cast<uint64_t>(e.as_u) << 16) | e.if_u;
    uint64_t h2 = (static_cast<uint64_t>(e.as_v) << 16) | e.if_v;
    return h1 ^ (h2 * 0x9e3779b97f4a7c15ULL + 0x9e3779b9ULL + (h1 << 6) + (h1 >> 2));
}

struct ScionEdgeHash {
    size_t operator()(const ScionEdge& e) const noexcept {
        return static_cast<size_t>(EdgeKey64(e));
    }
};

inline ScionEdge UndirectedEdge(const ScionEdge& e) noexcept {
    if (e.as_u < e.as_v || (e.as_u == e.as_v && e.if_u <= e.if_v)) {
        return e;
    }
    return ScionEdge{e.as_v, e.if_v, e.as_u, e.if_u};
}

struct PathPairKey {
    int a = -1;
    int b = -1;
    PathPairKey(int x, int y) noexcept : a(std::min(x, y)), b(std::max(x, y)) {}
    bool operator==(const PathPairKey& o) const noexcept { return a == o.a && b == o.b; }
    bool operator<(const PathPairKey& o) const noexcept { return a != o.a ? a < o.a : b < o.b; }
};

struct PathPairKeyHash {
    size_t operator()(const PathPairKey& k) const noexcept {
        return std::hash<uint64_t>{}((static_cast<uint64_t>(static_cast<uint32_t>(k.a)) << 32) |
                                     static_cast<uint32_t>(k.b));
    }
};

struct ScionPathInfo {
    int path_id = 0;
    uint32_t dst_as = 0;
    std::vector<ScionEdge> dir_edges;
    std::vector<ScionEdge> undir_edges;   // sorted unique
    std::vector<uint32_t> ases;           // sorted unique
    double expiry_ms = std::numeric_limits<double>::infinity();
    double static_latency_ms = -1.0;      // <0 if absent
    double static_bw_mbps = -1.0;         // <0 if absent
    uint16_t mtu = 1500;

    void Finalize() {
        undir_edges.clear();
        ases.clear();
        for (const auto& de : dir_edges) {
            undir_edges.push_back(UndirectedEdge(de));
            ases.push_back(de.as_u);
            ases.push_back(de.as_v);
        }
        std::sort(undir_edges.begin(), undir_edges.end());
        undir_edges.erase(std::unique(undir_edges.begin(), undir_edges.end()), undir_edges.end());
        std::sort(ases.begin(), ases.end());
        ases.erase(std::unique(ases.begin(), ases.end()), ases.end());
    }
};

// ---------------------------------------------------------------------------
// 2. Researched 5-Class Traffic Taxonomy (RFC 9621-9623 TAPS / MoQ / LEDBAT++ / RFC 8084)
// ---------------------------------------------------------------------------

enum class DeliveryMode {
    ReliableOrdered,
    DeadlinePartial,
    UnreliableEqualized
};

enum class TrafficClass {
    Auto,
    Interactive,
    RealtimeMedia,
    Bulk,
    Scavenger,
    ConstantRate
};

struct TrafficProfile {
    std::string name;
    double w_delay = 1.0;
    double w_jitter = 0.5;
    double yield_target_ms = std::numeric_limits<double>::infinity();
    DeliveryMode delivery_mode = DeliveryMode::ReliableOrdered;
    int max_k_cap = 4;
    bool ledbat_slowdown = false;
    double media_smooth_alpha = 0.0;
    bool circuit_breaker = false;
};

inline TrafficProfile GetTrafficProfile(TrafficClass tc) {
    constexpr double kInf = std::numeric_limits<double>::infinity();
    switch (tc) {
        case TrafficClass::Interactive:
            return {"interactive", 3.0, 1.5, kInf, DeliveryMode::ReliableOrdered, 2, false, 0.0, false};
        case TrafficClass::RealtimeMedia:
            return {"realtime_media", 2.5, 4.0, 25.0, DeliveryMode::DeadlinePartial, 2, false, 0.18, false};
        case TrafficClass::Scavenger:
            return {"scavenger", 1.0, 0.5, 25.0, DeliveryMode::ReliableOrdered, 3, true, 0.0, false};
        case TrafficClass::ConstantRate:
            return {"constant_rate", 0.25, 2.5, kInf, DeliveryMode::UnreliableEqualized, 4, false, 0.0, true};
        case TrafficClass::Bulk:
        case TrafficClass::Auto:
        default:
            return {"bulk", 1.0, 0.5, kInf, DeliveryMode::ReliableOrdered, 4, false, 0.0, false};
    }
}

// ---------------------------------------------------------------------------
// 3. O(1) Scale-Free Sliding Min/Max, Windowed Max Rate, Delivery Rate & Lock-In Ring
// ---------------------------------------------------------------------------

class SlidingMin {
  public:
    explicit SlidingMin(double window_ms = 10000.0)
        : half_win_(std::max(5.0, 0.5 * window_ms)) {}

    void Reset(double val, double now_ms) {
        cur_start_ = now_ms;
        cur_min_ = val;
        prev_min_ = val;
        has_val_ = true;
    }

    double Update(double val, double now_ms, double window_ms = -1.0) {
        if (window_ms > 0.0) {
            half_win_ = std::max(5.0, 0.5 * window_ms);
        }
        if (!has_val_) {
            Reset(val, now_ms);
            return val;
        }
        double elapsed = now_ms - cur_start_;
        if (elapsed >= 2.0 * half_win_) {
            prev_min_ = val;
            cur_min_ = val;
            cur_start_ = now_ms;
        } else if (elapsed >= half_win_) {
            prev_min_ = cur_min_;
            cur_min_ = val;
            cur_start_ = now_ms;
        } else if (val < cur_min_) {
            cur_min_ = val;
        }
        return std::min(cur_min_, prev_min_);
    }

    bool HasVal() const noexcept { return has_val_; }
    double Value(double fallback = 0.0) const noexcept {
        return has_val_ ? std::min(cur_min_, prev_min_) : fallback;
    }

  private:
    double half_win_;
    double cur_start_ = -1e12;
    double cur_min_ = std::numeric_limits<double>::infinity();
    double prev_min_ = std::numeric_limits<double>::infinity();
    bool has_val_ = false;
};

class SlidingMax {
  public:
    explicit SlidingMax(double window_ms = 30.0)
        : half_win_(std::max(5.0, 0.5 * window_ms)) {}

    void Reset(double val, double now_ms) {
        cur_start_ = now_ms;
        cur_max_ = val;
        prev_max_ = val;
        has_val_ = true;
    }

    double Update(double val, double now_ms, double window_ms = -1.0) {
        if (window_ms > 0.0) {
            half_win_ = std::max(5.0, 0.5 * window_ms);
        }
        if (!has_val_) {
            Reset(val, now_ms);
            return val;
        }
        double elapsed = now_ms - cur_start_;
        if (elapsed >= 2.0 * half_win_) {
            prev_max_ = val;
            cur_max_ = val;
            cur_start_ = now_ms;
        } else if (elapsed >= half_win_) {
            prev_max_ = cur_max_;
            cur_max_ = val;
            cur_start_ = now_ms;
        } else if (val > cur_max_) {
            cur_max_ = val;
        }
        return std::max(cur_max_, prev_max_);
    }

    bool HasVal() const noexcept { return has_val_; }
    double Value() const noexcept { return has_val_ ? std::max(cur_max_, prev_max_) : 0.0; }

  private:
    double half_win_;
    double cur_start_ = -1e12;
    double cur_max_ = 0.0;
    double prev_max_ = 0.0;
    bool has_val_ = false;
};

class WindowedMaxRate {
  public:
    explicit WindowedMaxRate(int win_rounds = 10) : win_rounds_(std::max(2, win_rounds)) {}

    void Update(double rate_mbps, int round_id) {
        double r = std::max(0.01, rate_mbps);
        if (!samples_.empty() && samples_.back().first == round_id) {
            if (r > samples_.back().second) samples_.back().second = r;
        } else {
            samples_.emplace_back(round_id, r);
            if (static_cast<int>(samples_.size()) > win_rounds_ + 2) {
                samples_.pop_front();
            }
        }
        int cutoff = round_id - win_rounds_;
        while (!samples_.empty() && samples_.front().first < cutoff) {
            samples_.pop_front();
        }
    }

    void DecayToward(double target_mbps, double alpha = 0.35) {
        double t = std::max(0.01, target_mbps);
        for (auto& kv : samples_) {
            if (kv.second > t) {
                kv.second = (1.0 - alpha) * kv.second + alpha * t;
            }
        }
    }

    void Reset(double rate_mbps, int round_id) {
        samples_.clear();
        samples_.emplace_back(round_id, std::max(0.01, rate_mbps));
    }

    double MaxVal(double fallback = 0.0) const {
        if (samples_.empty()) return fallback;
        double m = samples_.front().second;
        for (const auto& kv : samples_) {
            if (kv.second > m) m = kv.second;
        }
        return m;
    }

    size_t MemBytes() const noexcept { return sizeof(*this) + samples_.size() * sizeof(std::pair<int, double>); }

  private:
    int win_rounds_;
    std::deque<std::pair<int, double>> samples_;
};

class TimeBucketDeliveryEstimator {
  public:
    struct Bucket {
        double ts_ms;
        uint64_t cum_bytes;
        uint64_t cum_pkts;
    };

    double OnAck(double now_ms, uint32_t pkt_bytes, double min_rtt_ms, uint32_t pkts_acked = 1) {
        cum_bytes_ += static_cast<uint64_t>(pkt_bytes) * pkts_acked;
        cum_pkts_ += pkts_acked;
        double mr = std::max(0.5, min_rtt_ms);
        // Scale bucket step cleanly with min_rtt (uncapped so 32 buckets cover 3.84*min_rtt even at RTT > 1.9 s)
        double step_ms = std::max(0.25, 0.12 * mr);
        if (buckets_.empty() || (now_ms - last_bucket_ts_) >= step_ms) {
            if (buckets_.size() >= 32) buckets_.pop_front();
            buckets_.push_back({now_ms, cum_bytes_, cum_pkts_});
            last_bucket_ts_ = now_ms;
        }
        double target_span = std::max(2.0, 1.0 * mr);
        double min_span = std::max(0.8, 0.40 * mr);
        double max_span = std::max(4.0, 2.4 * target_span);

        const Bucket* best = nullptr;
        for (const auto& b : buckets_) {
            double span = now_ms - b.ts_ms;
            if (span >= min_span && span <= max_span) {
                best = &b;
                if (span <= 1.6 * target_span) break;
            }
        }
        if (!best) return -1.0;
        double span_ms = now_ms - best->ts_ms;
        uint64_t dp = cum_pkts_ - best->cum_pkts;
        uint64_t db = cum_bytes_ - best->cum_bytes;
        if (span_ms < min_span || dp < 3 || db == 0) return -1.0;
        return (static_cast<double>(db) * 8.0) / (span_ms * 1000.0);  // Mbps
    }

    size_t MemBytes() const noexcept { return sizeof(*this) + buckets_.size() * sizeof(Bucket); }

  private:
    uint64_t cum_bytes_ = 0;
    uint64_t cum_pkts_ = 0;
    std::deque<Bucket> buckets_;
    double last_bucket_ts_ = -1e12;
};

class LockInBucketRing {
  public:
    struct Bucket {
        int64_t bid;
        double sum_val;
        int cnt;
    };

    explicit LockInBucketRing(double bucket_ms = 10.0, size_t maxlen = 320)
        : bucket_ms_(bucket_ms), maxlen_(maxlen) {}

    void Add(double ts_ms, double val) {
        int64_t bid = static_cast<int64_t>(std::floor(ts_ms / bucket_ms_));
        if (!buckets_.empty() && buckets_.back().bid == bid) {
            buckets_.back().sum_val += val;
            buckets_.back().cnt += 1;
        } else if (!buckets_.empty() && bid < buckets_.back().bid) {
            if (bid < buckets_.front().bid) return;  // Drop stale pre-window PTO timestamps!
            int stop = std::max(0, static_cast<int>(buckets_.size()) - 32);
            for (int i = static_cast<int>(buckets_.size()) - 1; i >= stop; --i) {
                if (buckets_[i].bid == bid) {
                    buckets_[i].sum_val += val;
                    buckets_[i].cnt += 1;
                    return;
                }
            }
        } else {
            if (buckets_.size() >= maxlen_) buckets_.pop_front();
            buckets_.push_back({bid, val, 1});
        }
    }

    double BucketMs() const noexcept { return bucket_ms_; }
    const std::deque<Bucket>& Buckets() const noexcept { return buckets_; }
    size_t MemBytes() const noexcept { return sizeof(*this) + buckets_.size() * sizeof(Bucket); }

  private:
    double bucket_ms_;
    size_t maxlen_;
    std::deque<Bucket> buckets_;
};

// ---------------------------------------------------------------------------
// 4. Math Helpers: Sylvester-Hadamard, Detrending, Cholesky Log-Det, Scale-Free Queue Bounds
// ---------------------------------------------------------------------------

inline std::vector<std::vector<int>> SylvesterHadamard(int n) {
    std::vector<std::vector<int>> h = {{1}};
    while (static_cast<int>(h.size()) < n) {
        int m = static_cast<int>(h.size());
        std::vector<std::vector<int>> nxt(2 * m, std::vector<int>(2 * m, 0));
        for (int i = 0; i < m; ++i) {
            for (int j = 0; j < m; ++j) {
                int v = h[i][j];
                nxt[i][j] = v;
                nxt[i][j + m] = v;
                nxt[i + m][j] = v;
                nxt[i + m][j + m] = -v;
            }
        }
        h = std::move(nxt);
    }
    return h;
}

inline std::vector<double> LinearDetrend(const std::vector<double>& y) {
    int n = static_cast<int>(y.size());
    if (n <= 2) return y;
    double mean_x = 0.5 * (n - 1);
    double mean_y = 0.0;
    for (double v : y) mean_y += v;
    mean_y /= n;
    double num = 0.0, den = 0.0;
    for (int i = 0; i < n; ++i) {
        double dx = i - mean_x;
        num += dx * (y[i] - mean_y);
        den += dx * dx;
    }
    double slope = (den > 1e-12) ? (num / den) : 0.0;
    std::vector<double> out(n);
    for (int i = 0; i < n; ++i) {
        out[i] = y[i] - (mean_y + slope * (i - mean_x));
    }
    return out;
}

inline double CholeskyLogDet(const std::vector<std::vector<double>>& G) {
    int m = static_cast<int>(G.size());
    if (m == 0) return 0.0;
    std::vector<std::vector<double>> L(m, std::vector<double>(m, 0.0));
    double ld = 0.0;
    for (int i = 0; i < m; ++i) {
        for (int j = 0; j <= i; ++j) {
            double s = G[i][j];
            for (int k = 0; k < j; ++k) s -= L[i][k] * L[j][k];
            if (i == j) {
                if (s <= 1e-12) s = 1e-12;
                L[i][j] = std::sqrt(s);
                ld += 2.0 * std::log(L[i][j]);
            } else {
                L[i][j] = s / L[j][j];
            }
        }
    }
    return ld;
}

inline double PktSerMs(double bw_mbps, uint32_t pkt_bytes) noexcept {
    if (bw_mbps <= 0.01) return 0.5;
    return (static_cast<double>(pkt_bytes) * 8.0) / (bw_mbps * 1000.0);
}

struct WirelessThresholds {
    double t_pkt;
    double q_empty;
    double q_cong;
    bool hs_ambig;
};

inline WirelessThresholds GetWirelessThresholds(double bw_mbps, uint32_t pkt_bytes, double jit_ms) noexcept {
    double tp = PktSerMs(bw_mbps, pkt_bytes);
    // Fully scale-free across 5 Mbps .. 10 Gbps: no hardcoded 0.25ms / 269 Mbps hs_ambig cliff!
    return {tp, std::max(2.0 * tp, 0.75 * jit_ms), std::max(6.0 * tp, 1.8 * jit_ms), false};
}

// ---------------------------------------------------------------------------
// 5. Host-Wide Scale-Free Interface Graph & Causal Telemetry State
// ---------------------------------------------------------------------------

struct EdgeBelief {
    double d0_ms = 10.0;
    double q_ms = 0.0;
    double z_ms = 0.0;
    double bw_lower = 0.0;
    double bw_lower_ts = -1e9;
    double obs = 0.0;
    int probe_cnt = 0;
    double last_ts = -1e9;
    double last_probe_ms = -1e9;
    double last_acked_ms = -1e9;
};

struct QuarantineEntry {
    double expiry_ms = -1e9;
    int flaps = 0;
    double last_fail_ms = -1e9;
};

struct PathStats {
    double d0_ms = 25.0;
    SlidingMin min_rtt_win{10000.0};
    SlidingMin min_owd_win{10000.0};
    double srtt_ms = 50.0;
    double rttvar_ms = 5.0;
    double latest_rtt_ms = 50.0;
    double q_inst_ms = 0.0;
    double q_ewma_ms = 0.0;
    SlidingMin q_stand_win{25.0};
    SlidingMax q_peak_win{25.0};
    double q_stand_ms = 0.0;
    double q_recent_max_ms = 0.0;
    double jitter_ms = 0.5;
    double rev_q_ms = 0.0;
    double loss_ewma = 0.0;
    double ecn_ewma = 0.0;
    bool last_ack_ecn = false;
    bool has_rx_ts = false;
    bool has_ecn_obs = false;

    TimeBucketDeliveryEstimator deliv_est;
    WindowedMaxRate bw_max_filter{10};
    double pair_bw_mbps = 0.0;
    double pair_bw_ts = -1e9;
    double bw_mbps = 0.0;
    double bw_cur_mbps = 0.0;
    bool bw_measured = false;
    bool bw_from_data = false;
    bool cwnd_capped_flag = false;
    int consec_shrunk_rounds = 0;

    int round_id = 0;
    double round_start_ms = -1e9;
    double round_min_q = std::numeric_limits<double>::infinity();
    double round_max_q = 0.0;
    double round_min_raw_rtt = std::numeric_limits<double>::infinity();
    double round_min_raw_owd = std::numeric_limits<double>::infinity();
    int round_delivered = 0;
    int round_losses = 0;
    int round_ecn = 0;
    double round_loss_ewma = 0.0;

    double loss_lo_ewma = 0.0;
    double loss_lo_ts = -1e9;
    double last_round_loss_r = 0.0;

    int shift_consec_rounds = 0;
    bool has_shift_prev_floor = false;
    double shift_prev_floor = 0.0;
    bool leocc_drain_active = false;
    double leocc_drain_until_ms = -1e9;
    double leocc_drain_min_rtt = std::numeric_limits<double>::infinity();
    double leocc_drain_max_rtt = 0.0;
    double leocc_drain_min_owd = std::numeric_limits<double>::infinity();
    double leocc_old_min_rtt = 0.0;
    double leocc_old_min_owd = 0.0;
    bool has_leocc_old_owd = false;
    double shift_detected_ms = -1e9;
    double last_leocc_probe_ms = -1e9;

    int obs = 0;
    double last_ts = -1e9;
    double last_ack_ms = -1e9;
    double last_loss_ms = -1e9;
    double last_probe_ms = -1e9;
    int failed_probes = 0;
    bool verified = false;
};

struct LockInEpoch {
    int stage = 1;
    int L = 8;
    double eps = 0.16;
    double chip_ms = 50.0;
    double start_ms = 0.0;
    double end_ms = 0.0;
    double drain_ms = 100.0;
    std::vector<int> paths;
    std::unordered_map<int, std::vector<int>> codes;
    std::vector<std::vector<int>> null_codes;
    std::set<ScionEdge> e_bridge;
};

struct SbdCacheEntry {
    int status = 0;  // 0=ambig, 1=shared, -1=disjoint
    double expiry_ms = -1e9;
};

class ScaleFreeInterfaceGraph {
  public:
    bool allow_rx_ts = true;
    bool allow_ecn = true;
    bool allow_peer_coop = true;
    bool enable_leocc = true;
    SplitMix64 rng;

    std::unordered_map<ScionEdge, EdgeBelief, ScionEdgeHash> edge_beliefs;
    std::unordered_map<int, PathStats> path_stats;
    std::unordered_map<ScionEdge, QuarantineEntry, ScionEdgeHash> quarantined_edges;
    std::unordered_map<ScionEdge, double, ScionEdgeHash> sbl_edges;
    std::unordered_map<PathPairKey, double, PathPairKeyHash> latent_pairs;
    std::unordered_map<PathPairKey, SbdCacheEntry, PathPairKeyHash> sbd_cache;
    std::unordered_map<int, LockInBucketRing> lockin_rings;
    std::unordered_map<PathPairKey, std::deque<std::pair<double, double>>, PathPairKeyHash> lockin_z_hist;

    bool has_active_lockin = false;
    LockInEpoch active_lockin;
    double next_lockin_allowed_ms = 0.0;
    double last_lockin_step_ms = -1e9;
    int lockin_epochs_run = 0;
    int lockin_confirmed_pairs = 0;
    int lockin_sbl_detections = 0;
    double first_sbd_confirm_ms = -1.0;

    struct BwObs {
        double ts_ms;
        std::vector<ScionEdge> edges;
        double pbw;
    };
    std::deque<BwObs> bw_obs_log;
    std::unordered_map<ScionEdge, std::pair<double, double>, ScionEdgeHash> edge_upper_bw;
    std::unordered_map<ScionEdge, double, ScionEdgeHash> edge_narrow_prob;
    std::unordered_map<int, double> rev_bad_until;

    std::unordered_map<uint32_t, int> dst_shadow_probes_sent;
    int shadow_probes_sent = 0;
    double last_shadow_probe_ms = -1e9;
    double next_probe_allowed_ms = 0.0;
    std::map<std::pair<ScionEdge, ScionEdge>, int> io_probe_cnt;

    ScaleFreeInterfaceGraph(uint32_t seed = 42, bool rx_ts = true, bool ecn = true, bool coop = true)
        : allow_rx_ts(rx_ts), allow_ecn(ecn), allow_peer_coop(coop), rng(static_cast<uint64_t>(seed)) {}

    EdgeBelief& GetEdge(const ScionEdge& e) { return edge_beliefs[e]; }

    PathStats& GetPath(int pid, double prior_d0 = 25.0) {
        auto it = path_stats.find(pid);
        if (it != path_stats.end()) return it->second;
        PathStats ps;
        double d0 = std::max(1.0, prior_d0);
        ps.d0_ms = d0;
        ps.srtt_ms = 2.0 * d0;
        ps.rttvar_ms = 0.2 * d0;
        ps.latest_rtt_ms = 2.0 * d0;
        ps.q_stand_win = SlidingMin(std::max(15.0, d0));
        ps.q_peak_win = SlidingMax(std::max(15.0, d0));
        return path_stats.emplace(pid, std::move(ps)).first->second;
    }

    double ReferenceBwMbps(double now_ms, const std::vector<int>* cand_ids = nullptr) const {
        std::vector<double> bws;
        if (cand_ids) {
            bws.reserve(std::min(cand_ids->size(), path_stats.size()));
            for (int pid : *cand_ids) {
                auto it = path_stats.find(pid);
                if (it != path_stats.end() && it->second.bw_measured && it->second.bw_mbps > 0.01 &&
                    (now_ms - it->second.last_ts) < 20000.0) {
                    bws.push_back(it->second.bw_mbps);
                }
            }
        } else {
            bws.reserve(path_stats.size());
            for (const auto& kv : path_stats) {
                const auto& ps = kv.second;
                if (ps.bw_measured && ps.bw_mbps > 0.01 && (now_ms - ps.last_ts) < 20000.0) {
                    bws.push_back(ps.bw_mbps);
                }
            }
        }
        if (bws.empty()) return 0.0;
        std::sort(bws.begin(), bws.end(), std::greater<double>());
        if (bws.size() >= 2 && bws[1] >= 0.45 * bws[0]) return bws[1];
        return bws[0];
    }

    bool HasBwDifferentiation(double now_ms, const std::vector<int>* cand_ids = nullptr) const {
        std::vector<double> bws;
        if (cand_ids) {
            for (int pid : *cand_ids) {
                auto it = path_stats.find(pid);
                if (it != path_stats.end() && it->second.bw_measured && it->second.bw_mbps > 0.01 &&
                    (now_ms - it->second.last_ts) < 20000.0) {
                    bws.push_back(it->second.bw_mbps);
                }
            }
        } else {
            for (const auto& kv : path_stats) {
                const auto& ps = kv.second;
                if (ps.bw_measured && ps.bw_mbps > 0.01 && (now_ms - ps.last_ts) < 20000.0) {
                    bws.push_back(ps.bw_mbps);
                }
            }
        }
        if (bws.size() < 2) return false;
        std::sort(bws.begin(), bws.end());
        double med = bws[bws.size() / 2];
        return bws.back() >= 1.85 * std::max(0.01, med);
    }

    bool IsEdgeQuarantined(const ScionEdge& ue, double now_ms) const {
        if (quarantined_edges.empty()) return false;
        auto it = quarantined_edges.find(ue);
        return it != quarantined_edges.end() && now_ms < it->second.expiry_ms;
    }

    bool IsPathQuarantined(const ScionPathInfo& p, double now_ms) const {
        if (quarantined_edges.empty()) return false;
        for (const auto& ue : p.undir_edges) {
            if (IsEdgeQuarantined(ue, now_ms)) return true;
        }
        return false;
    }

    double PathQuarantineExpiry(const ScionPathInfo& p, double now_ms) const {
        (void)now_ms;
        double exp = -1e9;
        for (const auto& ue : p.undir_edges) {
            auto it = quarantined_edges.find(ue);
            if (it != quarantined_edges.end() && it->second.expiry_ms > exp) {
                exp = it->second.expiry_ms;
            }
        }
        return exp;
    }

    void QuarantineEdge(const ScionEdge& ue, double now_ms, double base_hold_ms = 5000.0) {
        auto it = quarantined_edges.find(ue);
        int flaps = 1;
        if (it != quarantined_edges.end() && (now_ms - it->second.last_fail_ms) < 60000.0) {
            flaps = it->second.flaps + 1;
        }
        double hold = std::min(60000.0, base_hold_ms * std::pow(2.0, std::min(flaps - 1, 4))) * rng.Uniform(0.8, 1.2);
        quarantined_edges[ue] = {now_ms + hold, flaps, now_ms};
    }

    void RecordEdgeAck(const ScionPathInfo& p, double now_ms) {
        for (const auto& de : p.dir_edges) {
            edge_beliefs[de].last_acked_ms = now_ms;
        }
        for (const auto& ue : p.undir_edges) {
            auto it = quarantined_edges.find(ue);
            if (it != quarantined_edges.end() && now_ms >= it->second.expiry_ms) {
                quarantined_edges.erase(it);
            }
        }
    }

    void RunUnitPropagation(double now_ms) {
        while (!bw_obs_log.empty() && (now_ms - bw_obs_log.front().ts_ms) > 12000.0) {
            bw_obs_log.pop_front();
        }
        double bw_ref = ReferenceBwMbps(now_ms);
        if (bw_ref <= 0.01 || !HasBwDifferentiation(now_ms)) {
            edge_narrow_prob.clear();
            return;
        }
        double hi_thresh = 0.55 * bw_ref;
        double elim_thresh = 0.40 * bw_ref;

        for (auto it = edge_upper_bw.begin(); it != edge_upper_bw.end();) {
            bool erase = (now_ms - it->second.second) > 10000.0;
            if (!erase) {
                auto ebit = edge_beliefs.find(it->first);
                if (ebit != edge_beliefs.end() && (now_ms - ebit->second.bw_lower_ts) < 10000.0 &&
                    ebit->second.bw_lower >= std::max(hi_thresh, 1.35 * it->second.first)) {
                    erase = true;
                }
            }
            if (erase) it = edge_upper_bw.erase(it);
            else ++it;
        }

        std::unordered_map<ScionEdge, double, ScionEdgeHash> new_nar;
        for (int iter = 0; iter < 2; ++iter) {
            new_nar.clear();
            for (const auto& obs : bw_obs_log) {
                if (obs.pbw >= elim_thresh) continue;
                std::vector<ScionEdge> suspects;
                bool explained = false;
                for (const auto& e : obs.edges) {
                    auto ebit = edge_beliefs.find(e);
                    if (ebit != edge_beliefs.end() && (now_ms - ebit->second.bw_lower_ts) < 10000.0 &&
                        ebit->second.bw_lower >= std::max(hi_thresh, 1.35 * obs.pbw)) {
                        continue;
                    }
                    auto ubit = edge_upper_bw.find(e);
                    if (ubit != edge_upper_bw.end() && ubit->second.first <= 1.25 * obs.pbw) {
                        explained = true;
                        break;
                    }
                    suspects.push_back(e);
                }
                if (explained || suspects.empty()) continue;
                if (suspects.size() == 1) {
                    const auto& s0 = suspects[0];
                    auto ubit = edge_upper_bw.find(s0);
                    if (ubit == edge_upper_bw.end() || obs.pbw < ubit->second.first) {
                        edge_upper_bw[s0] = {obs.pbw, now_ms};
                    }
                    new_nar[s0] = 0.96;
                } else {
                    double pe = 0.50 / static_cast<double>(suspects.size());
                    for (const auto& se : suspects) {
                        double cur = new_nar.count(se) ? new_nar[se] : 0.08;
                        new_nar[se] = std::min(0.85, 1.0 - (1.0 - cur) * (1.0 - pe));
                    }
                }
            }
        }
        edge_narrow_prob = std::move(new_nar);
    }

    double SblFraction(const ScionPathInfo& p, double now_ms) const {
        if (p.undir_edges.empty()) return 0.0;
        int hits = 0;
        for (const auto& ue : p.undir_edges) {
            auto it = sbl_edges.find(ue);
            if (it != sbl_edges.end() && now_ms < it->second) ++hits;
        }
        return static_cast<double>(hits) / static_cast<double>(p.undir_edges.size());
    }

    PathStats& Observe(const ScionPathInfo& pinfo,
                       double now_ms,
                       bool is_loss,
                       double rtt_ms,
                       double rel_owd_ms,  // NaN if unavailable
                       bool ecn_marked,
                       uint32_t pkt_bytes,
                       double pair_bw_mbps,  // <=0 if unavailable
                       double tx_time_ms,    // <0 if unavailable
                       bool is_shadow,
                       double prior_d0 = 25.0,
                       uint32_t acked_pkts = 1) {
        double eff_owd = allow_rx_ts ? rel_owd_ms : std::numeric_limits<double>::quiet_NaN();
        bool eff_ecn = allow_ecn && ecn_marked;
        double eff_pair = allow_peer_coop ? pair_bw_mbps : -1.0;

        PathStats& ent = GetPath(pinfo.path_id, prior_d0);
        double dt = (ent.last_ts > -1e8) ? std::max(0.0, now_ms - ent.last_ts) : 0.0;
        double dec = (dt > 0.0) ? std::exp(-dt / 6000.0) : 1.0;
        int n_edges = std::max(1, static_cast<int>(pinfo.dir_edges.size()));

        if (is_loss) {
            ent.loss_ewma = std::min(1.0, ent.loss_ewma * dec + 0.05);
            ent.round_losses += 1;
            ent.last_loss_ms = now_ms;
            ent.last_ts = now_ms;
            auto& ring = lockin_rings[pinfo.path_id];
            double imp = std::max(12.0, std::min(40.0, 0.5 * ent.srtt_ms));
            ring.Add(tx_time_ms >= 0.0 ? tx_time_ms : now_ms, imp);
            return ent;
        }

        ent.verified = true;
        ent.failed_probes = 0;
        ent.obs += 1;
        ent.last_ack_ms = now_ms;
        ent.last_ts = now_ms;
        ent.loss_ewma *= 0.96 * dec;
        ent.last_ack_ecn = eff_ecn;
        if (eff_ecn) {
            ent.has_ecn_obs = true;
            ent.ecn_ewma = std::min(1.0, 0.88 * (ent.ecn_ewma * dec) + 0.12);
            ent.round_ecn += 1;
        } else {
            ent.ecn_ewma = 0.95 * (ent.ecn_ewma * dec);
        }

        double min_rtt_now = ent.min_rtt_win.HasVal() ? ent.min_rtt_win.Value() : ent.srtt_ms;
        if (ent.round_start_ms < -1e8) {
            ent.round_start_ms = now_ms;
        } else if ((now_ms - ent.round_start_ms) >= std::max(10.0, min_rtt_now)) {
            CloseRound(ent, now_ms, min_rtt_now);
        }

        if (rtt_ms > 0.2) {
            ent.latest_rtt_ms = rtt_ms;
            double min_r = ent.min_rtt_win.Update(rtt_ms, now_ms);
            ent.d0_ms = std::max(0.5, 0.5 * min_r);
            if (ent.obs <= 1) {
                ent.srtt_ms = rtt_ms;
                ent.rttvar_ms = 0.15 * rtt_ms;
            } else {
                ent.rttvar_ms = 0.75 * ent.rttvar_ms + 0.25 * std::abs(ent.srtt_ms - rtt_ms);
                ent.srtt_ms = 0.875 * ent.srtt_ms + 0.125 * rtt_ms;
            }
            if (rtt_ms < ent.round_min_raw_rtt) ent.round_min_raw_rtt = rtt_ms;
            if (ent.leocc_drain_active) {
                if (rtt_ms < ent.leocc_drain_min_rtt) ent.leocc_drain_min_rtt = rtt_ms;
                if (rtt_ms > ent.leocc_drain_max_rtt) ent.leocc_drain_max_rtt = rtt_ms;
            }
        }

        double q_inst = 0.0;
        if (!std::isnan(eff_owd)) {
            ent.has_rx_ts = true;
            double min_ro = ent.min_owd_win.Update(eff_owd, now_ms);
            q_inst = std::max(0.0, eff_owd - min_ro);
            if (eff_owd < ent.round_min_raw_owd) ent.round_min_raw_owd = eff_owd;
            if (ent.leocc_drain_active && eff_owd < ent.leocc_drain_min_owd) {
                ent.leocc_drain_min_owd = eff_owd;
            }
            double rb_until = rev_bad_until.count(pinfo.path_id) ? rev_bad_until[pinfo.path_id] : 0.0;
            if (rtt_ms > 0.2 && ent.min_rtt_win.HasVal() && now_ms >= rb_until) {
                double rev_q = std::max(0.0, (rtt_ms - ent.min_rtt_win.Value()) - q_inst);
                ent.rev_q_ms = 0.75 * (ent.rev_q_ms * dec) + 0.25 * rev_q;
            }
        } else {
            double min_r = ent.min_rtt_win.HasVal() ? ent.min_rtt_win.Value() : ent.srtt_ms;
            q_inst = std::max(0.0, ent.latest_rtt_ms - min_r);
        }

        if (ent.leocc_drain_active && now_ms >= ent.leocc_drain_until_ms) {
            double old_m = ent.leocc_old_min_rtt;
            double d_rtt = std::isfinite(ent.leocc_drain_min_rtt) ? (ent.leocc_drain_min_rtt - old_m) : 0.0;
            double drain_spread = (std::isfinite(ent.leocc_drain_min_rtt) && ent.leocc_drain_max_rtt > 0.0)
                                      ? (ent.leocc_drain_max_rtt - ent.leocc_drain_min_rtt)
                                      : 1e9;
            // True propagation handover signature vs forward FIFO bufferbloat from a competitor:
            //   - Use std::isfinite() (clock-offset invariant for arbitrary +/-1e14 ns receiver offsets!)
            //   - When Rx timestamps are available: a true link/LEO handover shifts reverse OWD too
            //     (d_rev = d_rtt - d_owd >= 5.0ms), whereas forward FIFO bloat has d_rev ~= 0.0ms!
            //   - Wireless-tolerant loss gate: allow background random loss <= max(0.5%, 2.5*loss_lo+1.5%)
            //     so 1% random wireless drops do not falsely reject 67% of valid LEO handovers!
            bool rev_shifted = true;
            if (ent.has_rx_ts && ent.has_leocc_old_owd && std::isfinite(ent.leocc_drain_min_owd)) {
                double d_owd = ent.leocc_drain_min_owd - ent.leocc_old_min_owd;
                double d_rev = d_rtt - d_owd;
                rev_shifted = (d_rev >= 5.0);
            } else {
                rev_shifted = (drain_spread <= 3.0) &&
                              (ent.loss_lo_ewma >= 0.004 || (now_ms - ent.last_loss_ms) >= 3000.0);
            }
            double r_tot = static_cast<double>(std::max(1, ent.round_delivered + ent.round_losses));
            double r_lr = static_cast<double>(ent.round_losses) / r_tot;
            bool loss_ok = (ent.round_losses == 0) ||
                           (r_lr <= std::max(0.005, 2.5 * ent.loss_lo_ewma + 0.015));
            if (loss_ok && ent.ecn_ewma < 0.005 && rev_shifted &&
                d_rtt >= std::max(8.0, 0.20 * old_m) && drain_spread <= std::max(6.0, 0.25 * d_rtt)) {
                ent.min_rtt_win.Reset(ent.leocc_drain_min_rtt, now_ms);
                ent.d0_ms = std::max(0.5, 0.5 * ent.leocc_drain_min_rtt);
                if (std::isfinite(ent.leocc_drain_min_owd)) {
                    ent.min_owd_win.Reset(ent.leocc_drain_min_owd, now_ms);
                }
                ent.q_stand_win.Reset(0.0, now_ms);
                ent.q_peak_win.Reset(0.0, now_ms);
                ent.q_stand_ms = 0.0;
                ent.q_recent_max_ms = 0.0;
                ent.q_ewma_ms = 0.0;
                ent.shift_detected_ms = now_ms;
                q_inst = 0.0;
            }
            ent.last_leocc_probe_ms = now_ms;
            ent.leocc_drain_active = false;
            ent.shift_consec_rounds = 0;
            ent.has_shift_prev_floor = false;
        }

        ent.q_inst_ms = q_inst;
        ent.q_ewma_ms = 0.75 * (ent.q_ewma_ms * dec) + 0.25 * q_inst;
        if (q_inst < ent.round_min_q) ent.round_min_q = q_inst;
        if (q_inst > ent.round_max_q) ent.round_max_q = q_inst;

        double stand_span = std::max(1.0, 0.5 * ent.srtt_ms);
        double peak_span = std::max(4.0, 2.0 * ent.srtt_ms);
        double q_stand = ent.q_stand_win.Update(q_inst, now_ms, stand_span);
        double q_peak = ent.q_peak_win.Update(q_inst, now_ms, peak_span);
        ent.q_stand_ms = q_stand;
        ent.q_recent_max_ms = q_peak;
        double jit_s = std::max(0.0, q_inst - q_stand);
        if (jit_s >= ent.jitter_ms) {
            ent.jitter_ms = 0.75 * ent.jitter_ms + 0.25 * jit_s;
        } else {
            ent.jitter_ms = 0.94 * ent.jitter_ms + 0.06 * jit_s;
        }

        if (!is_shadow && pkt_bytes >= 256 && acked_pkts > 0) {
            ent.round_delivered += static_cast<int>(acked_pkts);
            double inst_mbps = ent.deliv_est.OnAck(now_ms, pkt_bytes, min_rtt_now, acked_pkts);
            if (inst_mbps > 0.01) {
                ent.bw_max_filter.Update(inst_mbps, ent.round_id);
                ent.bw_cur_mbps = (ent.bw_cur_mbps > 0.0) ? (0.65 * ent.bw_cur_mbps + 0.35 * inst_mbps) : inst_mbps;
                double wmax = ent.bw_max_filter.MaxVal(inst_mbps);
                bool pair_fresh = (ent.pair_bw_mbps > 0.0 && (now_ms - ent.pair_bw_ts) < 10000.0);
                bool congested = (ent.q_stand_ms > std::max(4.0, 1.5 * ent.jitter_ms) || ent.loss_ewma > 0.008);
                ent.bw_mbps = (pair_fresh && !congested && ent.pair_bw_mbps > wmax) ? ent.pair_bw_mbps : wmax;
                ent.bw_measured = true;
                ent.bw_from_data = true;
                for (const auto& e : pinfo.dir_edges) {
                    auto& ee = edge_beliefs[e];
                    if ((now_ms - ee.bw_lower_ts) > 8000.0 || wmax >= ee.bw_lower) {
                        ee.bw_lower = wmax;
                        ee.bw_lower_ts = now_ms;
                    } else if (congested && inst_mbps < 0.55 * ee.bw_lower) {
                        ee.bw_lower = 0.85 * ee.bw_lower + 0.15 * inst_mbps;
                        ee.bw_lower_ts = now_ms;
                    }
                }
            }
        }

        if (eff_pair > 0.05 && q_inst < std::max(4.0, 1.5 * ent.jitter_ms)) {
            double pbw = std::min(100000.0, eff_pair);
            ent.pair_bw_mbps = (ent.pair_bw_mbps <= 0.0) ? pbw : (0.5 * ent.pair_bw_mbps + 0.5 * pbw);
            ent.pair_bw_ts = now_ms;
            if (!ent.bw_from_data || pbw > ent.bw_mbps) {
                ent.bw_mbps = (!ent.bw_measured) ? pbw : std::max(ent.bw_mbps, pbw);
                ent.bw_measured = true;
            }
            for (const auto& e : pinfo.dir_edges) {
                auto& ee = edge_beliefs[e];
                if ((now_ms - ee.bw_lower_ts) > 8000.0 || pbw >= ee.bw_lower) {
                    ee.bw_lower = pbw;
                    ee.bw_lower_ts = now_ms;
                }
            }
            if (bw_obs_log.size() >= 96) bw_obs_log.pop_front();
            bw_obs_log.push_back({now_ms, pinfo.dir_edges, pbw});
            RunUnitPropagation(now_ms);
        }

        auto& ring = lockin_rings[pinfo.path_id];
        double ecn_imp = eff_ecn ? std::max(8.0, std::min(25.0, 0.35 * ent.srtt_ms)) : 0.0;
        ring.Add(tx_time_ms >= 0.0 ? tx_time_ms : now_ms, q_inst + ecn_imp);

        // O(|E|) Diagonal-Kalman edge belief update
        double d_scale = std::max(ent.d0_ms, 15.0);
        double z_imp = d_scale * (std::min(std::max(0.0, ent.loss_ewma - 0.002) / 0.025, 5.0) +
                                  0.6 * std::min(ent.ecn_ewma / 0.05, 4.0));
        double sum_d0 = 0.0, sum_q = 0.0, sum_z = 0.0, v_sum = 0.0;
        std::vector<double> vars_e;
        vars_e.reserve(pinfo.dir_edges.size());
        for (const auto& e : pinfo.dir_edges) {
            auto& ee = edge_beliefs[e];
            double edt = (ee.last_ts > -1e8) ? std::max(0.0, now_ms - ee.last_ts) : 0.0;
            double edec = (ee.last_ts > -1e8) ? std::exp(-edt / 6000.0) : 0.0;
            sum_d0 += ee.d0_ms;
            sum_q += ee.q_ms * edec;
            sum_z += ee.z_ms * edec;
            double ve = (ee.last_ts > -1e8) ? (1.0 / (ee.obs * std::exp(-edt / 30000.0) + 1.0)) : 1.0;
            vars_e.push_back(ve);
            v_sum += ve;
        }
        v_sum = std::max(v_sum, 1e-6);
        double k_scale = v_sum / (v_sum + 0.25);
        for (size_t i = 0; i < pinfo.dir_edges.size(); ++i) {
            auto& ee = edge_beliefs[pinfo.dir_edges[i]];
            double w_e = k_scale * (vars_e[i] / v_sum);
            double edt = (ee.last_ts > -1e8) ? std::max(0.0, now_ms - ee.last_ts) : 0.0;
            double edec = (edt > 0.0) ? std::exp(-edt / 6000.0) : 1.0;
            ee.d0_ms = std::max(0.5, ee.d0_ms + w_e * (ent.d0_ms - sum_d0));
            ee.q_ms = std::max(0.0, ee.q_ms * edec + w_e * (ent.q_ewma_ms - sum_q));
            ee.z_ms = std::max(0.0, ee.z_ms * edec + w_e * (z_imp - sum_z));
            ee.obs = ((edt > 0.0) ? (ee.obs * std::exp(-edt / 30000.0)) : ee.obs) + (1.0 / n_edges);
            ee.last_ts = now_ms;
        }

        RecordEdgeAck(pinfo, now_ms);
        return ent;
    }

    struct PotentialResult {
        double pot;
        double lcb;
        double uncert;
    };

    PotentialResult PredictPotential(const ScionPathInfo& pinfo,
                                     double now_ms,
                                     const TrafficProfile& profile,
                                     double prior_d0,
                                     double bw_ref,
                                     bool has_diff) const {
        double sbl_f = SblFraction(pinfo, now_ms);
        double sum_d0 = 0.0, sum_q = 0.0, sum_z = 0.0, var_sum = 0.0;
        int n_e = std::max(1, static_cast<int>(pinfo.dir_edges.size()));
        for (const auto& e : pinfo.dir_edges) {
            auto it = edge_beliefs.find(e);
            if (it == edge_beliefs.end() || it->second.last_ts < -1e8) {
                sum_d0 += std::max(4.0, prior_d0 / n_e);
                var_sum += 1.0;
            } else {
                const auto& ee = it->second;
                double edt = std::max(0.0, now_ms - ee.last_ts);
                double edec = std::exp(-edt / 6000.0);
                sum_d0 += ee.d0_ms;
                sum_q += ee.q_ms * edec;
                sum_z += ee.z_ms * edec;
                var_sum += 1.0 / (ee.obs * std::exp(-edt / 30000.0) + 1.0);
            }
        }
        double uncert = std::sqrt(var_sum);
        double graph_pot = profile.w_delay * sum_d0 + 3.0 * sum_q + sum_z + 60.0 * sbl_f;

        auto bw_pen = [&](double bw_val, double d_ref) -> double {
            if (!has_diff || bw_ref <= 0.01 || bw_val <= 0.0 || profile.w_delay >= 2.8) return 0.0;
            if (bw_val >= 0.85 * bw_ref) return 0.0;
            double ratio = std::min(8.0, bw_ref / std::max(0.01, bw_val));
            return 1.8 * std::max(d_ref, 15.0) * (ratio - 1.0);
        };

        auto pit = path_stats.find(pinfo.path_id);
        if (pit != path_stats.end() && pit->second.verified && (now_ms - pit->second.last_ts) < 15000.0) {
            const auto& pe = pit->second;
            double dt = std::max(0.0, now_ms - pe.last_ts);
            double dec = std::exp(-dt / 6000.0);
            double d_sc = std::max(pe.d0_ms, 15.0);
            double z_dir = d_sc * (std::min(std::max(0.0, pe.loss_ewma * dec - 0.002) / 0.025, 5.0) +
                                   0.6 * std::min((pe.ecn_ewma * dec) / 0.05, 4.0) + 2.5 * sbl_f);
            double jit_pen = profile.w_jitter * pe.jitter_ms;
            double dir_pot = profile.w_delay * pe.d0_ms + 3.0 * (pe.q_ewma_ms * dec) + jit_pen + z_dir;
            double alpha_dir = std::min(1.0, static_cast<double>(pe.obs) / (pe.obs + 2.0));
            double pot = alpha_dir * dir_pot + (1.0 - alpha_dir) * graph_pot;
            if (pe.bw_measured) {
                pot += bw_pen(pe.bw_mbps, pe.d0_ms);
            } else if (allow_peer_coop && has_diff && (pe.obs <= 12 || (now_ms - pe.last_ack_ms) > 1500.0)) {
                pot += bw_pen(0.35 * bw_ref, pe.d0_ms);
            }
            double age_s = std::max(0.0, (now_ms - std::max(pe.last_ack_ms, pe.last_probe_ms)) / 1000.0);
            double lcb = pot - 16.0 * uncert * (0.25 + 0.75 * std::min(1.0, age_s / 4.0));
            return {pot, lcb, uncert};
        }

        double fail_pen = (pit != path_stats.end() && pit->second.failed_probes > 0)
                              ? (500.0 * pit->second.failed_probes)
                              : 0.0;
        return {graph_pot + fail_pen, graph_pot + fail_pen - 16.0 * uncert, uncert};
    }

    size_t EstimateMemoryBytes() const {
        size_t sz = sizeof(*this);
        sz += edge_beliefs.size() * (sizeof(ScionEdge) + sizeof(EdgeBelief) + 32);
        for (const auto& kv : path_stats) {
            sz += sizeof(int) + sizeof(PathStats) + kv.second.deliv_est.MemBytes() + kv.second.bw_max_filter.MemBytes() + 32;
        }
        for (const auto& kv : lockin_rings) {
            sz += sizeof(int) + kv.second.MemBytes() + 32;
        }
        sz += quarantined_edges.size() * (sizeof(ScionEdge) + sizeof(QuarantineEntry) + 32);
        sz += sbl_edges.size() * (sizeof(ScionEdge) + sizeof(double) + 32);
        sz += latent_pairs.size() * (sizeof(PathPairKey) + sizeof(double) + 32);
        sz += sbd_cache.size() * (sizeof(PathPairKey) + sizeof(SbdCacheEntry) + 32);
        for (const auto& kv : lockin_z_hist) {
            sz += sizeof(PathPairKey) + kv.second.size() * sizeof(std::pair<double, double>) + 32;
        }
        for (const auto& bo : bw_obs_log) {
            sz += sizeof(BwObs) + bo.edges.capacity() * sizeof(ScionEdge);
        }
        sz += edge_upper_bw.size() * (sizeof(ScionEdge) + sizeof(std::pair<double, double>) + 32);
        sz += edge_narrow_prob.size() * (sizeof(ScionEdge) + sizeof(double) + 32);
        sz += rev_bad_until.size() * (sizeof(int) + sizeof(double) + 32);
        sz += dst_shadow_probes_sent.size() * (sizeof(uint32_t) + sizeof(int) + 32);
        sz += io_probe_cnt.size() * (2 * sizeof(ScionEdge) + sizeof(int) + 48);
        return sz;
    }

  private:
    void CloseRound(PathStats& ent, double now_ms, double min_rtt_now) {
        if (ent.bw_from_data && ent.bw_cur_mbps > 0.01 && !ent.cwnd_capped_flag) {
            double wmax = ent.bw_max_filter.MaxVal(ent.bw_cur_mbps);
            if (ent.q_stand_ms > std::max({8.0, 2.0 * ent.jitter_ms, 0.25 * min_rtt_now}) &&
                ent.bw_cur_mbps < 0.80 * wmax) {
                ent.consec_shrunk_rounds += 1;
                if (ent.consec_shrunk_rounds >= 3) {
                    ent.bw_max_filter.DecayToward(ent.bw_cur_mbps, 0.40);
                    ent.bw_mbps = ent.bw_max_filter.MaxVal(ent.bw_cur_mbps);
                    if (ent.pair_bw_mbps > 0.0) ent.pair_bw_mbps = std::min(ent.pair_bw_mbps, ent.bw_mbps);
                }
            } else {
                ent.consec_shrunk_rounds = 0;
            }
        }

        double rmq = ent.round_min_q;
        int tot_r = std::max(1, ent.round_delivered + ent.round_losses);
        double loss_r = static_cast<double>(ent.round_losses) / tot_r;
        if (tot_r >= 4) {
            ent.round_loss_ewma = 0.60 * ent.round_loss_ewma + 0.40 * loss_r;
        }
        double jump_thresh = std::max(10.0, 0.25 * min_rtt_now);
        double spread = std::isfinite(rmq) ? std::max(0.0, ent.round_max_q - rmq) : 1e9;
        bool rx_rev_shifted_r = true;
        if (ent.has_rx_ts && ent.min_owd_win.HasVal() &&
            std::isfinite(ent.round_min_raw_rtt) && std::isfinite(ent.round_min_raw_owd)) {
            double d_rtt_r = ent.round_min_raw_rtt - min_rtt_now;
            double d_owd_r = ent.round_min_raw_owd - ent.min_owd_win.Value();
            rx_rev_shifted_r = ((d_rtt_r - d_owd_r) >= 5.0);
        }
        if (!ent.leocc_drain_active && rx_rev_shifted_r && std::isfinite(rmq) && rmq >= jump_thresh &&
            spread <= std::max(4.0, 0.20 * rmq) && loss_r < 0.08 && ent.round_ecn == 0 && ent.ecn_ewma < 0.005) {
            if (!ent.has_shift_prev_floor || std::abs(rmq - ent.shift_prev_floor) <= std::max(4.0, 0.20 * rmq)) {
                ent.shift_consec_rounds += 1;
                ent.shift_prev_floor = ent.has_shift_prev_floor ? (0.5 * ent.shift_prev_floor + 0.5 * rmq) : rmq;
                ent.has_shift_prev_floor = true;
            } else {
                ent.shift_consec_rounds = 1;
                ent.shift_prev_floor = rmq;
                ent.has_shift_prev_floor = true;
            }
            if (enable_leocc && ent.shift_consec_rounds >= 3 && (now_ms - ent.shift_detected_ms) >= 3000.0 &&
                (now_ms - ent.last_leocc_probe_ms) >= 4000.0) {
                ent.leocc_drain_active = true;
                ent.leocc_drain_until_ms = now_ms + std::max(40.0, 1.5 * ent.srtt_ms);
                ent.leocc_drain_min_rtt = std::numeric_limits<double>::infinity();
                ent.leocc_drain_max_rtt = 0.0;
                ent.leocc_drain_min_owd = std::numeric_limits<double>::infinity();
                ent.leocc_old_min_rtt = min_rtt_now;
                ent.has_leocc_old_owd = ent.min_owd_win.HasVal();
                ent.leocc_old_min_owd = ent.has_leocc_old_owd ? ent.min_owd_win.Value() : 0.0;
            }
        } else if (!ent.leocc_drain_active) {
            ent.shift_consec_rounds = 0;
            ent.has_shift_prev_floor = false;
        }

        ent.round_id += 1;
        ent.round_start_ms = now_ms;
        ent.round_min_q = std::numeric_limits<double>::infinity();
        ent.round_max_q = 0.0;
        ent.round_min_raw_rtt = std::numeric_limits<double>::infinity();
        ent.round_min_raw_owd = std::numeric_limits<double>::infinity();
        ent.round_delivered = 0;
        ent.round_losses = 0;
        ent.round_ecn = 0;
    }
};

// ---------------------------------------------------------------------------
// 6. Per-Subflow CC State & Engines (P1+ MP-BBRv3-Q+, P2+ MP-Copa-SF+,
//    External-OLIA Adapter, Draft-Exact BBRv3, v2.1 Coupled-CUBIC, LEDBAT++)
// ---------------------------------------------------------------------------

enum class CcEngineType {
    P1_MPBBRv3Q,
    P2_MPCopaSF,
    V3_ExtOliaAdapter,
    V21_CoupledCubic,
    MPQUIC_OLIA,
    Draft_BBRv3_SP,
    Copa_SP
};

// Internal coexistence ablation profile (public production default is ALWAYS Auto).
enum class CoexistenceProfile {
    Auto,
    CubicStrict,
    BbrCompetitive
};

enum class BbrMode { STARTUP, DRAIN, PROBE_BW_DOWN, PROBE_BW_CRUISE, PROBE_BW_REFILL, PROBE_BW_UP, PROBE_RTT };

struct SubflowCcState {
    double cwnd = 10.0;
    double ssthresh = std::numeric_limits<double>::infinity();
    double w_max = 10.0;
    double cubic_epoch_ms = -1.0;
    double cubic_k = 0.0;
    double cubic_origin = 10.0;
    double w_tcp = 10.0;
    double rate_b_ms = 250.0;
    double last_loss_red_ms = -1e9;
    double last_loss_tick_ms = -1e9;
    double last_ecn_red_ms = -1e9;
    double last_media_red_ms = -1e9;

    // P1+ / Draft BBRv3 state
    BbrMode bbr_mode = BbrMode::STARTUP;
    double bbr_phase_start_ms = -1e9;
    int bbr_phase_round = 0;
    double bbr_full_bw = 0.0;
    int bbr_full_bw_cnt = 0;
    double bbr_inflight_hi = std::numeric_limits<double>::infinity();
    double bbr_bw_lo = std::numeric_limits<double>::infinity();
    double bbr_next_probe_rtt_ms = -1.0;
    int bbr_last_round_id = -1;
    int bbr_round_acked = 0;
    int bbr_round_lost = 0;
    int bbr_round_raw_lost = 0;
    int bbr_round_ecn = 0;
    bool bbr_round_reduced = false;
    int bbr_consec_q_rounds = 0;
    int bbr_clean_up_cycles = 0;
    double bbr_cubic_epoch_ms = -1.0;
    double bbr_cubic_wmax = 10.0;
    double bbr_cubic_k = 0.0;
    double bbr_cubic_wtcp = 10.0;
    int bbr_non_yielding_rounds = 0;

    bool causal_probe_active = false;
    double causal_probe_tx_after_ms = -1e9;
    double causal_probe_end_ms = -1e9;
    int causal_probe_acked = 0;
    int causal_probe_lost = 0;
    double causal_probe_max_q = 0.0;
    int causal_probe_consec_hits = 0;

    double bbr_prev_cut_w = 0.0;
    int bbr_starve_ratchet = 0;
    double bbr_ny_hold_until_ms = -1e9;
    int last_nc = 1;
    int handback_applied_nc = 1;
    int nc1_consec_rounds = 0;

    bool has_leocc_saved_cwnd = false;
    double leocc_saved_cwnd = 10.0;
    double media_cwnd_cap = std::numeric_limits<double>::infinity();
    bool l4s_capable = false;
    bool l4s_fallback = false;
    int l4s_classic_rounds = 0;
    int bbr_bw_lo_clean_cycles = 0;
    int policer_hits = 0;
    double policer_until_ms = -1e9;

    // P2+ / SP-Copa state
    double copa_delta = 0.5;
    double copa_vel = 1.0;
    int copa_dir = 0;
    int copa_dir_rounds = 0;
    int copa_last_round_id = -1;
    double copa_last_cwnd = 10.0;
    bool copa_comp_mode = false;
    int copa_no_drain_rounds = 0;
    std::deque<double> copa_q_hist;

    // OLIA state (for MPQUIC-OLIA & External-OLIA Adapter Seam!)
    uint64_t olia_bytes_since_loss = 0;
    uint64_t olia_prev_loss_bytes = 0;

    // C4 LEDBAT++ scavenger state
    double ledbat_slowdown_until_ms = -1e9;
    double ledbat_next_slowdown_ms = -1.0;
    double ledbat_ramp_start_ms = -1e9;
    double ledbat_saved_ssthresh = 0.0;

    double target_media_bps = 0.0;

    void Init(double base_rtt_ms, uint32_t pkt_bytes, bool l4s = false) {
        double r = std::max(4.0, base_rtt_ms);
        cwnd = 10.0;
        ssthresh = std::numeric_limits<double>::infinity();
        w_max = 10.0;
        cubic_origin = 10.0;
        w_tcp = 10.0;
        rate_b_ms = (10.0 * pkt_bytes) / r;
        l4s_capable = l4s;
    }
};

struct SubflowRuntime {
    uint32_t inflight = 0;
    uint32_t max_cwnd = 200000;
    uint32_t pkt_bytes = 1400;
    double srtt_ms = 100.0;
    double min_rtt_ms = 100.0;
    double latest_rtt_ms = 100.0;
    uint64_t total_acked = 0;
    double delivery_rate_b_ms = 0.0;
};

struct ResearchKnobs {
    bool enable_causal_wireless = true;
    bool enable_ny_ratchet = true;
    bool enable_unit_prop_edge = true;
    bool enable_l4s_fallback = true;
    bool enable_leocc = true;
    bool enable_policer_guard = true;
    bool enable_wrx_gate = true;
    double lockin_eps_scale = 1.0;
    double lockin_z_scale = 1.0;
    double ny_bloat_ratio = 0.55;
    double wireless_q_scale = 1.0;
};

// --- P1+ (MP-BBRv3-Q+): Flagship Unified Controller ---
class MPBBRv3QEngine {
  public:
    static double LossThresh(const PathStats* pe, double q_stand, double bw_mbps, uint32_t pkt_b, double jit,
                             const ResearchKnobs& rk = ResearchKnobs{}) {
        auto wt = GetWirelessThresholds(bw_mbps, pkt_b, jit);
        double loss_lo = pe ? pe->loss_lo_ewma : 0.0;
        double q_pk = pe ? pe->q_recent_max_ms : q_stand;
        double qs = rk.wireless_q_scale;
        bool truly_empty = (q_stand <= qs * std::max(1.5 * wt.t_pkt, 0.60 * jit)) &&
                           (q_pk <= qs * std::max(3.0 * wt.t_pkt, 1.20 * jit));
        if (truly_empty) return std::max(0.04, std::min(0.09, 2.2 * loss_lo + 0.04));
        if (loss_lo >= 0.004 && (q_stand <= qs * std::max(3.5 * wt.t_pkt, 1.25 * jit) ||
                                 (pe && pe->has_ecn_obs && pe->ecn_ewma < 0.15 && q_stand < 25.0))) {
            return std::min(0.08, std::max(0.04, 2.5 * loss_lo + 0.015));
        }
        return std::min(0.08, std::max(0.005, 2.2 * loss_lo + 0.005));
    }

    static void ApplyLossBound(SubflowCcState& ce,
                               double ref_in,
                               double bw_eff_mbps,
                               int n_c,
                               double now_ms,
                               int rid,
                               double q_stand,
                               double rtt_ms,
                               bool from_ecn,
                               double ecn_ewma,
                               double bdp_pkts,
                               uint32_t pkt_b = 1400,
                               CoexistenceProfile coex = CoexistenceProfile::Auto,
                               const ResearchKnobs& rk = ResearchKnobs{}) {
        (void)ecn_ewma;
        (void)bdp_pkts;
        (void)pkt_b;
        if (ce.bbr_mode == BbrMode::STARTUP && !from_ecn) {
            ce.cwnd = std::max(4.0, 0.78 * ref_in);
            ce.bbr_mode = BbrMode::DRAIN;
            ce.bbr_phase_start_ms = now_ms;
            ce.bbr_phase_round = rid;
            ce.bbr_round_reduced = true;
            ce.last_loss_red_ms = now_ms;
            if (rk.enable_causal_wireless) {
                ce.causal_probe_active = true;
                ce.causal_probe_tx_after_ms = now_ms + 0.6 * rtt_ms;
                ce.causal_probe_end_ms = now_ms + 2.4 * rtt_ms;
                ce.causal_probe_acked = 0;
                ce.causal_probe_lost = 0;
                ce.causal_probe_max_q = 0.0;
            }
            return;
        }

        // Coupled RFC 6356 + RFC 8312 CUBIC (balanced across synchronized deep FIFOs, AQMs & multi-flow):
        double beta = 0.70 / (1.0 + 0.16 * std::max(0, n_c - 1));
        double prev_hi = std::isfinite(ce.bbr_inflight_hi) ? ce.bbr_inflight_hi : ref_in;
        double cur_w = std::min(ref_in, prev_hi);

        // Scale-free Starvation-Ratchet Proof of a Non-Yielding Queue-Bloating Peer (BBRv1/BBRv3):
        // STRICTLY requires BOTH:
        //   (1) Persistent severe queue bloat relative to base RTT: q_stand >= max(10.0ms, 0.55 * min_rtt)
        //       (Zero false triggers on multi-flow CUBIC FIFOs or AQMs!)
        //   (2) 3 consecutive rapid starvation cuts: cur_w < 0.85 * prev_cut_w
        //       OR pinned at the starvation floor (cur_w <= 6.0 && prev_cut_w <= 7.5) within ratch_win!
        double min_rtt_s = std::max(2.0, std::min(rtt_ms, rtt_ms - q_stand));
        bool severe_bloat = (q_stand >= std::max(10.0, rk.ny_bloat_ratio * min_rtt_s));
        if (rk.enable_ny_ratchet && severe_bloat && coex != CoexistenceProfile::CubicStrict) {
            double ratch_win = std::max(15.0 * rtt_ms, 1000.0);
            bool pinned_starved = (cur_w <= 6.0 && ce.bbr_prev_cut_w <= 7.5);
            // On non-ECN FIFOs, require shrinking into genuine starvation (cur_w <= 25.0) so
            // multi-flow CUBIC startup collisions (80 -> 55 -> 38) never falsely trigger ny_hold.
            // On ECN queues with severe standing bloat (>= 0.55 * min_rtt despite AQM marking),
            // a non-ECN/non-yielding peer (e.g. BBRv1 on CoDel+ECN) is proven at any cur_w <= 80.0!
            double starve_ceil = (from_ecn || coex == CoexistenceProfile::BbrCompetitive) ? 80.0 : 25.0;
            int ratch_need = (coex == CoexistenceProfile::BbrCompetitive) ? 2 : 3;
            bool shrunk = (ce.bbr_prev_cut_w > 0.0 && cur_w <= starve_ceil && cur_w < 0.85 * ce.bbr_prev_cut_w) || pinned_starved;
            if (shrunk && (now_ms - ce.last_loss_red_ms) <= ratch_win) {
                ce.bbr_starve_ratchet += 1;
            } else {
                ce.bbr_starve_ratchet = 0;
            }
            ce.bbr_prev_cut_w = cur_w;
            if (ce.bbr_starve_ratchet >= ratch_need) {
                ce.bbr_ny_hold_until_ms = now_ms + std::max(50.0 * min_rtt_s, 4000.0);
                ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
                ce.bbr_cubic_epoch_ms = -1.0;
                ce.bbr_starve_ratchet = 0;
                ce.bbr_non_yielding_rounds = 0;
                ce.bbr_round_reduced = true;
                ce.last_loss_red_ms = now_ms;
                ce.bbr_mode = BbrMode::PROBE_BW_UP;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
                return;
            }
        } else {
            ce.bbr_starve_ratchet = 0;
            ce.bbr_prev_cut_w = cur_w;
        }

        if (cur_w < ce.bbr_cubic_wmax) {
            ce.bbr_cubic_wmax = cur_w * (1.0 + beta) / 2.0;
        } else {
            ce.bbr_cubic_wmax = cur_w;
        }
        double new_hi = std::max(4.0, cur_w * beta);
        ce.bbr_inflight_hi = new_hi;
        ce.bbr_cubic_epoch_ms = now_ms;
        double c_cub = 0.4 / std::pow(static_cast<double>(n_c), 2.4);
        ce.bbr_cubic_k = std::cbrt(std::max(0.0, ce.bbr_cubic_wmax - new_hi) / std::max(c_cub, 1e-6));
        ce.bbr_cubic_wtcp = new_hi;
        ce.bbr_bw_lo = std::max(0.02, std::min(ce.bbr_bw_lo, bw_eff_mbps * (n_c == 1 ? 0.85 : 0.72)));
        ce.bbr_bw_lo_clean_cycles = 0;
        ce.bbr_clean_up_cycles = 0;
        ce.bbr_round_reduced = true;
        ce.last_loss_red_ms = now_ms;
        if (!from_ecn && rk.enable_causal_wireless) {
            ce.causal_probe_active = true;
            ce.causal_probe_tx_after_ms = now_ms + 0.6 * rtt_ms;
            ce.causal_probe_end_ms = now_ms + 2.6 * rtt_ms;
            ce.causal_probe_acked = 0;
            ce.causal_probe_lost = 0;
            ce.causal_probe_max_q = 0.0;
        }
        ce.bbr_non_yielding_rounds = 0;
        if (ce.bbr_mode == BbrMode::STARTUP || ce.bbr_mode == BbrMode::PROBE_BW_UP) {
            ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
            ce.bbr_phase_start_ms = now_ms;
            ce.bbr_phase_round = rid;
        }
    }

    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      PathStats* pe,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      int n_c,
                      double rwnd_cap,
                      const TrafficProfile& profile,
                      CoexistenceProfile coex = CoexistenceProfile::Auto,
                      const ResearchKnobs& rk = ResearchKnobs{}) {
        if (now_ms <= ce.last_loss_red_ms) return;
        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : sf.srtt_ms);
        double min_rtt = std::max(2.0, (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : sf.min_rtt_ms);
        double q_stand = pe ? pe->q_stand_ms : std::max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms);
        double jit = pe ? pe->jitter_ms : 0.5;
        int rid = pe ? pe->round_id : 0;
        double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
        double bw_cur = (pe && pe->bw_cur_mbps > 0.0) ? pe->bw_cur_mbps : data_bw;
        double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(32.0, 1.25 * rwnd_cap));

        if (ce.bbr_next_probe_rtt_ms < 0.0) ce.bbr_next_probe_rtt_ms = now_ms + 10000.0;

        // One-shot LeoCC 1-RTT drain probe
        if (pe && pe->leocc_drain_active) {
            if (!ce.has_leocc_saved_cwnd) {
                ce.leocc_saved_cwnd = ce.cwnd;
                ce.has_leocc_saved_cwnd = true;
            }
            double bw_d = std::max(0.02, data_bw > 0.0 ? data_bw : (ce.leocc_saved_cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0));
            ce.cwnd = std::max(4.0, 0.60 * ce.leocc_saved_cwnd);
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, 0.60 * bw_d * 125.0);
            return;
        } else if (ce.has_leocc_saved_cwnd) {
            if (!pe || (now_ms - pe->shift_detected_ms) >= 200.0) {
                ce.cwnd = std::max(ce.cwnd, ce.leocc_saved_cwnd);
            }
            ce.has_leocc_saved_cwnd = false;
        }

        if (pe && (now_ms - pe->shift_detected_ms) < 100.0 && ce.bbr_mode != BbrMode::STARTUP &&
            (pe->loss_lo_ewma >= 0.004 || (now_ms - ce.last_loss_red_ms) >= 2000.0)) {
            ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
            ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
            ce.bbr_cubic_epoch_ms = -1.0;
            ce.bbr_mode = BbrMode::PROBE_BW_REFILL;
            ce.bbr_phase_start_ms = now_ms;
            ce.bbr_phase_round = rid;
        }

        ce.bbr_round_acked += 1;
        if (ecn_marked) ce.bbr_round_ecn += 1;

        double est_mbps = (data_bw > 0.01) ? data_bw : (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0);
        double bw_eff_mbps = std::max(0.02, std::min(est_mbps, ce.bbr_bw_lo));
        double bw_b_ms = bw_eff_mbps * 125.0;
        double bdp_pkts = std::max(4.0, (bw_b_ms * min_rtt) / std::max<double>(pkt_b, 1.0));

        if (pe) {
            // Non-contradictory cwnd-starvation flag (only true when finite cap holds cwnd < 0.75*BDP)
            pe->cwnd_capped_flag = std::isfinite(ce.bbr_inflight_hi) && (ce.cwnd < 0.75 * bdp_pkts);
        }

        // Smoothly renew non-yielding peer hold if severe bloat still persists near expiry
        double t_pkt_ack = PktSerMs(est_mbps, pkt_b);
        if (now_ms < ce.bbr_ny_hold_until_ms && (ce.bbr_ny_hold_until_ms - now_ms) <= 800.0 &&
            q_stand >= std::max(10.0, rk.ny_bloat_ratio * min_rtt)) {
            ce.bbr_ny_hold_until_ms = now_ms + std::max(50.0 * min_rtt, 4000.0);
        }

        // One-shot RFC 6356 pre-SBD inflight handback when Lock-In newly confirms higher coupling n_c!
        // Only updates handback_applied_nc when handback actually applies (never skipped by STARTUP,
        // and protected against brief n_c flaps via sustained nc1_consec_rounds decay!).
        bool ny_active_now = (now_ms < ce.bbr_ny_hold_until_ms);
        if (n_c > ce.handback_applied_nc && !ny_active_now && ce.bbr_mode != BbrMode::STARTUP) {
            double scale = std::pow(static_cast<double>(ce.handback_applied_nc) / static_cast<double>(n_c), 0.90);
            ce.cwnd = std::max(4.0, ce.cwnd * scale);
            if (std::isfinite(ce.bbr_inflight_hi)) {
                ce.bbr_inflight_hi = std::max(4.0, ce.bbr_inflight_hi * scale);
            } else {
                ce.bbr_inflight_hi = ce.cwnd;
            }
            ce.bbr_cubic_wmax = std::max(ce.cwnd, ce.bbr_cubic_wmax * scale);
            ce.bbr_cubic_wtcp = ce.bbr_inflight_hi;
            if (!ce.l4s_capable || ce.l4s_fallback) {
                ce.bbr_cubic_epoch_ms = now_ms;
                double c_cub_h = 0.4 / std::pow(static_cast<double>(n_c), 2.4);
                ce.bbr_cubic_k = std::cbrt(std::max(0.0, ce.bbr_cubic_wmax - ce.bbr_inflight_hi) / std::max(c_cub_h, 1e-6));
            }
            ce.handback_applied_nc = n_c;
        }
        if (n_c != ce.last_nc) {
            if (ce.bbr_cubic_epoch_ms >= 0.0 && std::isfinite(ce.bbr_inflight_hi)) {
                double c_cub_h = 0.4 / std::pow(static_cast<double>(n_c), 2.4);
                ce.bbr_cubic_k = std::cbrt(std::max(0.0, ce.bbr_cubic_wmax - ce.bbr_inflight_hi) / std::max(c_cub_h, 1e-6));
                ce.bbr_cubic_epoch_ms = now_ms;
            }
            ce.last_nc = n_c;
        }

        // Classic RFC 3168 ECN vs Negotiated L4S (with RFC 9331 Classic-Queue Coexistence Fallback!)
        if (ecn_marked && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
            double ecn_f = pe ? pe->ecn_ewma : 0.10;
            // RFC 9331 Classic-Queue Fallback (validated on live Linux 7.0 DualPI2/CoDel + ns-3 L4S-CoDel):
            // Evaluate only after exiting STARTUP/DRAIN so initial 2x pacing overshoot never false-triggers
            // on genuine L4S DualPI2 (~1-2ms L-queue, ~15% CE). Trigger Classic ECT(0) fallback after 3
            // consecutive ECN-marked rounds if EITHER:
            //   (a) deep Classic AQM queue (q_stand >= max(8ms, 0.25*min_rtt)) at any marking rate
            //       (catches Linux Classic CoDel/PIE where 1/sqrt(count) marks ~0.04-0.5% of packets), OR
            //   (b) saturated CE with elevated standing queue (ecn_f >= 0.35 && q_stand >= 3.5ms)
            //       (catches single-queue 1ms-CeThreshold AQM shared with Classic CUBIC at ~5ms target).
            if (rk.enable_l4s_fallback && ce.l4s_capable && !ce.l4s_fallback &&
                ce.bbr_mode != BbrMode::STARTUP && ce.bbr_mode != BbrMode::DRAIN) {
                bool deep_classic_q = (q_stand >= std::max(8.0, 0.25 * min_rtt));
                bool shared_ce_bloat = (ecn_f >= 0.35 && q_stand >= 3.5);
                if (deep_classic_q || shared_ce_bloat) {
                    ce.l4s_classic_rounds += 1;
                    if (ce.l4s_classic_rounds >= 3) {
                        ce.l4s_fallback = true;
                    }
                } else if (q_stand < 2.5) {
                    ce.l4s_classic_rounds = 0;
                }
            }

            if (ny_active_now) {
                // During time-bounded non-yielding peer hold (e.g. vs ECN-ignoring BBRv1 on CoDel+ECN):
                // Match authentic BBRv3 ECN threshold (only back off if ecn_r >= 70% AND queue severely bloated)!
                int min_e = std::min(12, std::max(4, static_cast<int>(0.5 * bdp_pkts)));
                int tot_e = std::max(min_e, ce.bbr_round_acked + ce.bbr_round_lost);
                double ecn_r = static_cast<double>(ce.bbr_round_ecn) / tot_e;
                double ny_min_cw = std::min(cwnd_max, std::max(4.0, std::min(12.0, 0.45 * bdp_pkts / n_c)));
                if (ecn_r >= 0.70 && q_stand >= std::max(10.0, 0.80 * min_rtt) && ce.cwnd > ny_min_cw) {
                    ce.bbr_inflight_hi = std::max(ny_min_cw, std::min(ce.bbr_inflight_hi, std::max<double>(sf.inflight, ce.cwnd)) * 0.80);
                    ce.cwnd = std::max(ny_min_cw, std::min(ce.cwnd, ce.bbr_inflight_hi));
                }
            } else if (!ce.l4s_capable || ce.l4s_fallback) {
                ApplyLossBound(ce, std::max<double>(sf.inflight, ce.cwnd), bw_eff_mbps, n_c, now_ms, rid,
                               q_stand, rtt_ms, true, ecn_f, bdp_pkts, pkt_b, coex, rk);
                ce.cwnd = std::max(4.0, std::min(ce.cwnd, ce.bbr_inflight_hi));
            } else {
                // True RFC 9331 Prague proportional ECN backoff (no 1/(1+0.18*(n_c-1)) over-cut!)
                double beta_ecn = std::max(0.50, 1.0 - 0.50 * ecn_f);
                double cur_cap = std::min(std::max<double>(sf.inflight, ce.cwnd), ce.bbr_inflight_hi);
                ce.bbr_inflight_hi = std::max(4.0, cur_cap * beta_ecn);
                ce.bbr_bw_lo = std::max(0.02, std::min(ce.bbr_bw_lo, bw_eff_mbps) * std::max(0.75, beta_ecn));
                ce.cwnd = std::max(4.0, std::min(ce.cwnd, ce.bbr_inflight_hi));
                ce.bbr_clean_up_cycles = 0;
                ce.bbr_non_yielding_rounds = 0;
                ce.bbr_ny_hold_until_ms = -1e9;
            }
            ce.last_ecn_red_ms = now_ms;
            if (ce.bbr_mode == BbrMode::STARTUP) {
                ce.bbr_mode = BbrMode::DRAIN;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
            }
        }

        // Strict Post-Cut Causal Loss-Elasticity Probe (scale-free across 5M..1G, no hs_ambig cliff!)
        double lat_rtt = pe ? pe->latest_rtt_ms : rtt_ms;
        double tx_est = now_ms - lat_rtt;
        double q_inst_now = pe ? pe->q_inst_ms : q_stand;
        if (ce.causal_probe_active) {
            if (tx_est >= ce.causal_probe_tx_after_ms) {
                ce.causal_probe_acked += 1;
                if (q_inst_now > ce.causal_probe_max_q) ce.causal_probe_max_q = q_inst_now;
            }
            if (now_ms >= ce.causal_probe_end_ms) {
                int post_tot = ce.causal_probe_acked + ce.causal_probe_lost;
                if (pe && post_tot >= 8) {
                    auto wt_p = GetWirelessThresholds(est_mbps, pkt_b, jit);
                    double post_lr = static_cast<double>(ce.causal_probe_lost) / post_tot;
                    double q_lim_p = rk.wireless_q_scale * std::max(4.0 * wt_p.t_pkt, 1.5 * jit);
                    bool ecn_clean_wireless = (pe->has_ecn_obs && pe->ecn_ewma < 0.15 && q_stand < 25.0);
                    bool pipe_quiet = ((ce.causal_probe_max_q <= q_lim_p) && (q_stand <= rk.wireless_q_scale * std::max(2.0 * wt_p.t_pkt, 0.75 * jit))) || ecn_clean_wireless;
                    if (ce.causal_probe_lost == 0) {
                        ce.causal_probe_consec_hits = 0;
                        // Bayesian statistical-power guard: only decay loss_lo_ewma on 0-loss probe
                        // when post_tot >= 35 packets (small windows have high P(0 drops) even at 2% wireless!)
                        if (post_tot >= 35) {
                            double dec_w = (post_tot >= 120) ? 0.70 : 0.88;
                            pe->loss_lo_ewma *= dec_w;
                            pe->loss_lo_ts = now_ms;
                        }
                    } else if (pipe_quiet && post_lr >= 0.003 && post_lr < 0.12) {
                        ce.causal_probe_consec_hits += 1;
                        double w_lr = (ce.causal_probe_lost >= 2) ? 0.50 : 0.30;
                        double est_lr = (ce.causal_probe_lost >= 2) ? post_lr : std::min(post_lr, 0.05);
                        pe->loss_lo_ewma = (1.0 - w_lr) * pe->loss_lo_ewma + w_lr * est_lr;
                        pe->loss_lo_ts = now_ms;
                    } else {
                        ce.causal_probe_consec_hits = 0;
                        pe->loss_lo_ewma *= 0.60;
                        pe->loss_lo_ts = now_ms;
                    }
                }
                ce.causal_probe_active = false;
            }
        }

        // Elastic-Regime RFC 6356 + RFC 8312 Multipath CUBIC Envelope (plus L4S Prague AI when l4s active)
        double loss_lo_now = pe ? pe->loss_lo_ewma : 0.0;
        bool ny_active = (now_ms < ce.bbr_ny_hold_until_ms);
        if (std::isfinite(ce.bbr_inflight_hi) && ce.bbr_mode != BbrMode::STARTUP) {
            if (rk.enable_causal_wireless && loss_lo_now >= 0.004 && now_ms >= ce.policer_until_ms) {
                ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
                ce.bbr_cubic_epoch_ms = -1.0;
            } else if (ny_active) {
                // During non-yielding peer hold, exit slow CUBIC envelope into coupled BBRv3 probing
                ce.bbr_cubic_epoch_ms = -1.0;
                ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
            } else if (ce.l4s_capable && !ce.l4s_fallback && ce.bbr_cubic_epoch_ms < 0.0 && !ecn_marked) {
                // Prague coupled additive increase on non-CE ACKs when operating in genuine L4S mode
                ce.bbr_inflight_hi = std::min(cwnd_max, ce.bbr_inflight_hi + 1.0 / (std::max(ce.bbr_inflight_hi, 1.0) * n_c * n_c));
            } else if (ce.bbr_cubic_epoch_ms >= 0.0 &&
                       (sf.inflight + 4 >= 0.70 * ce.bbr_inflight_hi || ce.bbr_inflight_hi <= std::min(20.0, 0.5 * bdp_pkts))) {
                double c_cub = 0.4 / std::pow(static_cast<double>(n_c), 2.4);
                double beta_c = 0.70 / (1.0 + 0.16 * std::max(0, n_c - 1));
                double t_s = std::max(0.0, (now_ms - ce.bbr_cubic_epoch_ms) / 1000.0);
                double rtt_s = std::max(0.002, rtt_ms / 1000.0);
                double dt_k = t_s + rtt_s - ce.bbr_cubic_k;
                double w_cub = c_cub * (dt_k * dt_k * dt_k) + ce.bbr_cubic_wmax;
                double alpha_tcp = (3.0 * (1.0 - beta_c) / (1.0 + beta_c)) / std::pow(static_cast<double>(n_c), 2.3);
                ce.bbr_cubic_wtcp += alpha_tcp / std::max(ce.bbr_inflight_hi, 1.0);
                double target_hi = std::max(w_cub, ce.bbr_cubic_wtcp);
                double d_hi = std::max(0.0, std::min(0.5, (target_hi - ce.bbr_inflight_hi) / std::max(ce.bbr_inflight_hi, 1.0)));
                ce.bbr_inflight_hi = std::min(cwnd_max, ce.bbr_inflight_hi + std::max(d_hi, 0.01 / std::max(ce.bbr_inflight_hi, 1.0)));
                if (ce.bbr_inflight_hi > std::max(2.2 * bdp_pkts, 2.5 * ce.bbr_cubic_wmax) &&
                    q_stand < std::max(2.0 * t_pkt_ack, jit) && (!pe || pe->loss_ewma < 0.001)) {
                    ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                    ce.bbr_cubic_epoch_ms = -1.0;
                }
            }
        }

        // Single-authority per-round model update
        bool new_round = (rid != ce.bbr_last_round_id);
        double loss_thresh = 0.02;
        if (new_round) {
            int tot_r = std::max(1, ce.bbr_round_acked + ce.bbr_round_lost);
            double loss_r = static_cast<double>(ce.bbr_round_lost) / tot_r;
            int min_r_pkts = std::min(16, std::max(4, static_cast<int>(0.5 * bdp_pkts)));

            // Decay handback_applied_nc back to 1 only after sustained n_c == 1 (avoids flap double-cuts)
            if (n_c == 1) {
                ce.nc1_consec_rounds += 1;
                if (ce.nc1_consec_rounds >= 8) ce.handback_applied_nc = 1;
            } else {
                ce.nc1_consec_rounds = 0;
            }

            // Reachable low-queue early cancellation of ny_hold (moved out of unreachable ApplyLossBound!)
            if (ny_active) {
                if (q_stand < std::max(4.0 * t_pkt_ack, 0.25 * min_rtt)) {
                    ce.bbr_non_yielding_rounds += 1;
                    if (ce.bbr_non_yielding_rounds >= 4) {
                        ce.bbr_ny_hold_until_ms = -1e9;
                        ce.bbr_non_yielding_rounds = 0;
                        ny_active = false;
                    }
                } else {
                    ce.bbr_non_yielding_rounds = 0;
                }
            }

            if (pe && tot_r >= std::min(8, min_r_pkts)) {
                // Contradiction check: deep standing queue + non-ECN wired tail drops disprove any
                // stale wireless loss_lo_ewma (prevents trapped llo >= 0.004 on congested wired FIFOs!)
                if (pe->loss_lo_ewma > 0.0 && q_stand >= std::max(10.0, 0.30 * min_rtt) &&
                    loss_r >= 0.02 && (!pe->has_ecn_obs || pe->ecn_ewma >= 0.05)) {
                    pe->loss_lo_ewma *= 0.45;
                    pe->loss_lo_ts = now_ms;
                } else if ((ce.bbr_mode == BbrMode::DRAIN || ce.bbr_mode == BbrMode::PROBE_BW_DOWN ||
                            ce.bbr_mode == BbrMode::PROBE_RTT) && loss_r == 0.0 && tot_r >= 35) {
                    // Bayesian power guard: never wipe loss_lo_ewma on tiny 0-loss rounds (<35 pkts)
                    // where P(0 losses | 1-3% wireless) is 35%-75%!
                    pe->loss_lo_ewma *= (tot_r >= 120 ? 0.68 : 0.85);
                    pe->loss_lo_ts = now_ms;
                } else if ((now_ms - pe->loss_lo_ts) > 8000.0) {
                    pe->loss_lo_ewma *= 0.80;
                }
                pe->last_round_loss_r = loss_r;
            }

            // Token-Bucket Policer guard (scale-free across 5M..1G, requires >= 3 drops & >= 24 pkts
            // so a single 3% wireless drop on a small window 1/7=14% NEVER falsely trips policer!):
            auto wt_r = GetWirelessThresholds(est_mbps, pkt_b, jit);
            double q_pk_r = pe ? pe->q_recent_max_ms : q_stand;
            bool empty_r = rk.enable_causal_wireless &&
                           (q_stand <= rk.wireless_q_scale * std::max(1.5 * wt_r.t_pkt, 0.60 * jit)) &&
                           (q_pk_r <= rk.wireless_q_scale * std::max(2.5 * wt_r.t_pkt, 1.20 * jit));
            // Token-bucket policers commonly carry 1-2 packets (~2.5*t_pkt standing, ~3.5*t_pkt peak),
            // strictly below shallow_15p (15*t_pkt) and all AQM/FIFO bottlenecks.
            bool policer_q = (q_stand <= std::max(2.5 * wt_r.t_pkt, 0.80 * jit)) &&
                             (q_pk_r <= std::max(3.5 * wt_r.t_pkt, 1.50 * jit));
            int raw_tot_r = std::max(1, ce.bbr_round_acked + ce.bbr_round_raw_lost);
            double raw_loss_r = static_cast<double>(ce.bbr_round_raw_lost) / raw_tot_r;
            if (rk.enable_policer_guard && policer_q && raw_tot_r >= 24 && ce.bbr_round_raw_lost >= 3 && raw_loss_r >= 0.08 && bw_cur > 0.05) {
                // Massive empty-pipe rate-wall burst (>=12% & >=8 drops in >=40 pkts) proves a zero-queue
                // token-bucket policer in 1 round (P < 1e-5 under 3% wireless); smaller bursts require 2 hits.
                if (raw_tot_r >= 40 && ce.bbr_round_raw_lost >= 8 && raw_loss_r >= 0.12) {
                    ce.policer_hits = 2;
                } else {
                    ce.policer_hits += 1;
                }
                if (ce.policer_hits >= 2) {
                    if (pe) {
                        pe->loss_lo_ewma = 0.0;
                        pe->bw_max_filter.DecayToward(bw_cur, 0.70);
                        pe->bw_mbps = pe->bw_max_filter.MaxVal(bw_cur);
                    }
                    ce.bbr_bw_lo = std::min(ce.bbr_bw_lo, 0.96 * bw_cur);
                    ce.bbr_inflight_hi = std::min(ce.bbr_inflight_hi, std::max(4.0, 1.02 * (bw_cur * 125.0 * min_rtt) / std::max<double>(pkt_b, 1.0)));
                    ce.bbr_cubic_epoch_ms = -1.0;
                    ce.policer_until_ms = now_ms + 8000.0;
                    ce.bbr_bw_lo_clean_cycles = 0;
                    ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                    ce.bbr_phase_start_ms = now_ms;
                    ce.bbr_phase_round = rid;
                    ce.bbr_round_reduced = true;
                }
            } else {
                if (raw_loss_r < 0.04 && ce.bbr_mode != BbrMode::PROBE_BW_DOWN && ce.bbr_mode != BbrMode::DRAIN) {
                    ce.policer_hits = std::max(0, ce.policer_hits - 1);
                }
                if (!policer_q && q_stand > std::max(4.0 * wt_r.t_pkt, 1.5 * jit)) {
                    ce.policer_until_ms = -1e9;
                }
            }

            loss_thresh = LossThresh(pe, q_stand, est_mbps, pkt_b, jit, rk);

            if (ce.bbr_round_lost > 0 && loss_r >= loss_thresh && !ce.bbr_round_reduced) {
                if (!empty_r) {
                    if (!ny_active) {
                        ApplyLossBound(ce, std::max<double>(sf.inflight, ce.cwnd), bw_eff_mbps, n_c, now_ms, rid,
                                       q_stand, rtt_ms, false, pe ? pe->ecn_ewma : 0.0, bdp_pkts, pkt_b, coex, rk);
                    } else if (tot_r >= min_r_pkts &&
                               ((ce.bbr_mode == BbrMode::PROBE_BW_UP && loss_r >= 0.02 && ce.bbr_round_lost >= 2) ||
                                (loss_r >= 0.12 && ce.bbr_round_lost >= 4))) {
                        // Authentic draft-ietf-ccwg-bbr upper-bound adaptation during ny_active:
                        // adapts inflight_hi in PROBE_BW_UP (and caps runaway >=12% multi-flow meltdowns)
                        double cur_in = std::max<double>(sf.inflight, ce.cwnd);
                        double ny_beta = (ce.bbr_mode == BbrMode::PROBE_BW_UP)
                                             ? (0.78 / (1.0 + 0.14 * std::max(0, n_c - 1)))
                                             : 0.85;
                        double ny_min_cw = std::min(cwnd_max, std::max(10.0, 0.45 * bdp_pkts / n_c));
                        ce.bbr_inflight_hi = std::max(ny_min_cw, std::min(ce.bbr_inflight_hi, cur_in) * ny_beta);
                        ce.cwnd = std::max(ny_min_cw, std::min(ce.cwnd, ce.bbr_inflight_hi));
                        ce.bbr_round_reduced = true;
                        ce.last_loss_red_ms = now_ms;
                        if (ce.bbr_mode == BbrMode::PROBE_BW_UP) {
                            ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
                            ce.bbr_phase_start_ms = now_ms;
                            ce.bbr_phase_round = rid;
                        }
                    }
                }
            } else if (ce.bbr_mode == BbrMode::PROBE_BW_UP && loss_r < (ny_active ? 0.02 : loss_thresh) &&
                       (ce.bbr_round_ecn == 0 || ny_active)) {
                if (ce.bbr_cubic_epoch_ms < 0.0 && std::isfinite(ce.bbr_inflight_hi)) {
                    ce.bbr_inflight_hi += std::max(ny_active ? 3.0 : 2.0, ((ny_active ? 0.30 : 0.25) * bdp_pkts) / n_c);
                } else if (std::isfinite(ce.bbr_inflight_hi) &&
                           q_stand <= 2.0 * wt_r.t_pkt && q_pk_r <= 2.0 * wt_r.t_pkt &&
                           (now_ms - ce.last_loss_red_ms) >= 2500.0 &&
                           (!pe || (pe->loss_ewma < 0.002 && pe->ecn_ewma < 0.005))) {
                    // Clean uncongested PROBE_BW_UP cycles (both standing AND 2-RTT peak queue empty,
                    // >=2.5s since last wired drop) release stale cap after capacity increase (10M -> 40M!)
                    // while NEVER firing falsely on a shallow 15p shared FIFO or active CoDel+ECN queue!
                    ce.bbr_clean_up_cycles += 1;
                    if (ce.bbr_clean_up_cycles >= 2) {
                        ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                        ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
                        ce.bbr_cubic_epoch_ms = -1.0;
                        ce.bbr_clean_up_cycles = 0;
                    }
                }
            }

            if (ce.bbr_mode == BbrMode::STARTUP) {
                if (data_bw >= 1.25 * ce.bbr_full_bw && data_bw > 0.01) {
                    ce.bbr_full_bw = data_bw;
                    ce.bbr_full_bw_cnt = 0;
                } else if (data_bw > 0.01) {
                    ce.bbr_full_bw_cnt += 1;
                }
                if (ce.cwnd >= std::max(10.0, 0.5 * bdp_pkts) &&
                    q_stand >= std::max({8.0, 2.2 * jit, 0.20 * min_rtt})) {
                    ce.bbr_consec_q_rounds += 1;
                } else {
                    ce.bbr_consec_q_rounds = 0;
                }
                if (ce.bbr_full_bw_cnt >= 3 || ce.bbr_consec_q_rounds >= 2) {
                    ce.bbr_mode = BbrMode::DRAIN;
                    ce.bbr_phase_start_ms = now_ms;
                    ce.bbr_phase_round = rid;
                }
            }

            ce.bbr_last_round_id = rid;
            ce.bbr_round_acked = 0;
            ce.bbr_round_lost = 0;
            ce.bbr_round_raw_lost = 0;
            ce.bbr_round_ecn = 0;
            ce.bbr_round_reduced = false;
        }

        // BBRv3 ProbeBW state transitions
        if (ce.bbr_mode == BbrMode::DRAIN) {
            if (sf.inflight <= 1.00 * bdp_pkts || (now_ms - ce.bbr_phase_start_ms) >= 1.5 * min_rtt) {
                ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_DOWN) {
            if (sf.inflight <= 0.95 * bdp_pkts || (now_ms - ce.bbr_phase_start_ms) >= std::max(min_rtt, 15.0)) {
                ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
                if (std::isfinite(ce.bbr_bw_lo)) {
                    if (now_ms < ce.policer_until_ms) {
                        ce.bbr_bw_lo *= 1.03;
                    } else {
                        ce.bbr_bw_lo_clean_cycles += 1;
                        if (ce.bbr_bw_lo_clean_cycles >= 2) {
                            ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
                        } else {
                            ce.bbr_bw_lo *= 1.18;
                        }
                    }
                }
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_CRUISE) {
            bool policer_active = (now_ms < ce.policer_until_ms);
            double cruise_ms = std::max(4.0 * min_rtt, 180.0) * n_c * (policer_active ? 2.5 : 1.0);
            if ((now_ms - ce.bbr_phase_start_ms) >= cruise_ms) {
                ce.bbr_mode = BbrMode::PROBE_BW_REFILL;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_REFILL) {
            if ((rid - ce.bbr_phase_round) >= 1 || (now_ms - ce.bbr_phase_start_ms) >= min_rtt) {
                ce.bbr_mode = BbrMode::PROBE_BW_UP;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
                ce.bbr_full_bw = std::max(0.01, bw_cur);
                if (ny_active && std::isfinite(ce.bbr_inflight_hi)) {
                    ce.bbr_inflight_hi += std::max(3.0, (0.25 * bdp_pkts) / n_c);
                }
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_UP) {
            double up_elapsed = now_ms - ce.bbr_phase_start_ms;
            double up_target = std::min(1.25 * bdp_pkts, ce.bbr_inflight_hi);
            // Authentic BBRv3 PROBE_BW_UP bandwidth-growth hold: if pipe is clean and bandwidth just
            // jumped >= 15% (e.g. cap_swing 10M->40M or corridor uncork), stay in UP until it plateaus!
            double t_pkt_up = PktSerMs(est_mbps, pkt_b);
            if (!std::isfinite(ce.bbr_inflight_hi) && q_stand <= 2.5 * t_pkt_up &&
                bw_cur >= 1.15 * std::max(0.01, ce.bbr_full_bw)) {
                ce.bbr_full_bw = bw_cur;
                ce.bbr_phase_start_ms = now_ms;
            } else if (up_elapsed >= min_rtt && (sf.inflight >= up_target || up_elapsed >= 2.0 * min_rtt)) {
                ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
            }
        }

        if (ce.bbr_mode != BbrMode::STARTUP && ce.bbr_mode != BbrMode::PROBE_RTT && now_ms >= ce.bbr_next_probe_rtt_ms) {
            ce.bbr_mode = BbrMode::PROBE_RTT;
            ce.bbr_phase_start_ms = now_ms;
        } else if (ce.bbr_mode == BbrMode::PROBE_RTT && (now_ms - ce.bbr_phase_start_ms) >= std::max(150.0, min_rtt)) {
            ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
            ce.bbr_phase_start_ms = now_ms;
            ce.bbr_next_probe_rtt_ms = now_ms + 10000.0;
        }

        double t_pkt_c = PktSerMs(est_mbps, pkt_b);
        bool policer_active = (now_ms < ce.policer_until_ms);
        bool clean_pipe = !policer_active && (q_stand <= 2.5 * t_pkt_c) && !std::isfinite(ce.bbr_inflight_hi);
        double p_gain = 1.0, c_gain = 1.75;
        switch (ce.bbr_mode) {
            case BbrMode::STARTUP:
                p_gain = 2.0 / std::sqrt(static_cast<double>(n_c));
                c_gain = 2.0;
                break;
            case BbrMode::DRAIN:
                p_gain = 0.75;
                c_gain = 2.0;
                break;
            case BbrMode::PROBE_BW_DOWN:
                p_gain = clean_pipe ? 0.94 : 0.88;
                c_gain = 2.0;
                break;
            case BbrMode::PROBE_BW_CRUISE:
                p_gain = policer_active ? 0.98 : ((ny_active || clean_pipe) ? 1.02 : 1.00);
                c_gain = ny_active ? std::min(3.2, std::max(2.0, 1.35 * rtt_ms / min_rtt)) : 1.75;
                break;
            case BbrMode::PROBE_BW_REFILL:
                p_gain = policer_active ? 0.98 : (clean_pipe ? 1.02 : 1.00);
                c_gain = ny_active ? std::min(3.2, std::max(2.0, 1.35 * rtt_ms / min_rtt)) : 1.85;
                break;
            case BbrMode::PROBE_BW_UP:
                p_gain = policer_active ? (1.0 + 0.06 / n_c) : (1.0 + 0.25 / n_c);
                c_gain = ny_active ? std::min(3.5, std::max(2.0, 1.45 * rtt_ms / min_rtt)) : 2.0;
                break;
            case BbrMode::PROBE_RTT:
                p_gain = 0.75;
                c_gain = 0.5;
                break;
        }
        if (profile.media_smooth_alpha > 0.0) p_gain = std::min(p_gain, 1.02);

        double min_rate = std::max(1.0, (2.0 * pkt_b) / rtt_ms);
        double rate_b_ms = min_rate;
        if (ce.bbr_mode == BbrMode::STARTUP) {
            if ((sf.inflight + 4 >= 0.70 * ce.cwnd) || ce.cwnd <= std::max(12.0, 0.5 * bdp_pkts)) {
                ce.cwnd = std::min(cwnd_max, ce.cwnd + 1.0 / n_c);
            }
            if (std::isfinite(ce.bbr_inflight_hi)) ce.cwnd = std::min(ce.cwnd, ce.bbr_inflight_hi);
            if (std::isfinite(ce.media_cwnd_cap)) ce.cwnd = std::min(ce.cwnd, ce.media_cwnd_cap);
            rate_b_ms = std::max(bw_b_ms * p_gain, (ce.cwnd * pkt_b) / rtt_ms * std::min(1.5, p_gain));
        } else {
            double target_cwnd = std::max(4.0, c_gain * bdp_pkts);
            if (ce.bbr_cubic_epoch_ms >= 0.0 && std::isfinite(ce.bbr_inflight_hi)) {
                target_cwnd = std::max(4.0, std::min(cwnd_max, ce.bbr_inflight_hi));
            } else {
                if (ny_active && ce.bbr_mode == BbrMode::PROBE_BW_UP) {
                    // Allow recovery from starved bw_max_filter against non-yielding BBR peers!
                    target_cwnd = std::max(target_cwnd, std::min(cwnd_max, ce.cwnd + std::max(6.0, 0.35 * bdp_pkts) / n_c));
                }
                if (std::isfinite(ce.bbr_inflight_hi)) target_cwnd = std::min(target_cwnd, std::max(4.0, ce.bbr_inflight_hi));
            }
            if (std::isfinite(ce.media_cwnd_cap)) target_cwnd = std::min(target_cwnd, std::max(4.0, ce.media_cwnd_cap));
            if (ce.bbr_mode == BbrMode::PROBE_RTT) target_cwnd = std::max(4.0, 0.5 * bdp_pkts);
            if (ce.cwnd < target_cwnd) {
                ce.cwnd = std::min(cwnd_max, ce.cwnd + std::min(2.0, std::max(0.35, (target_cwnd - ce.cwnd) / std::max(ce.cwnd, 4.0))));
            } else {
                ce.cwnd = std::max(4.0, 0.85 * ce.cwnd + 0.15 * target_cwnd);
            }
            if (std::isfinite(ce.media_cwnd_cap)) {
                rate_b_ms = std::max(min_rate, (ce.media_cwnd_cap * pkt_b) / rtt_ms);
            } else if (policer_active && data_bw > 0.01) {
                rate_b_ms = std::max(min_rate, p_gain * bw_b_ms);
            } else if (std::isfinite(ce.bbr_inflight_hi)) {
                rate_b_ms = std::max(min_rate, 1.00 * (ce.cwnd * pkt_b) / rtt_ms);
            } else if (ny_active && ce.bbr_mode == BbrMode::PROBE_BW_UP) {
                rate_b_ms = std::max({min_rate, p_gain * bw_b_ms, 1.20 * (ce.cwnd * pkt_b) / rtt_ms});
            } else if (data_bw > 0.01) {
                rate_b_ms = std::max(min_rate, p_gain * bw_b_ms);
            } else {
                rate_b_ms = std::max(min_rate, (ce.cwnd * pkt_b) / rtt_ms);
            }
        }
        ce.rate_b_ms = std::max(min_rate, rate_b_ms);
        ce.target_media_bps = std::min(bw_eff_mbps, (bw_cur > 0.0 ? bw_cur : bw_eff_mbps)) * 1e6;
    }

    static void OnLoss(SubflowCcState& ce, PathStats* pe, double now_ms, double tx_ms, uint32_t pkt_b, int n_c,
                       CoexistenceProfile coex = CoexistenceProfile::Auto,
                       const ResearchKnobs& rk = ResearchKnobs{}) {
        // Guard round loss count against stale pre-reduction bursts (fixes double-reaction on STARTUP exit!)
        ce.bbr_round_raw_lost += 1;
        bool sent_after = (tx_ms < 0.0 || tx_ms > ce.last_loss_red_ms);
        if (sent_after) ce.bbr_round_lost += 1;
        ce.last_loss_tick_ms = now_ms;
        if (ce.causal_probe_active && tx_ms >= 0.0 && tx_ms >= ce.causal_probe_tx_after_ms) {
            ce.causal_probe_lost += 1;
        }
        if (ce.bbr_round_reduced || !sent_after) return;

        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : 40.0);
        double q_stand = pe ? pe->q_stand_ms : 0.0;
        double jit = pe ? pe->jitter_ms : 0.5;
        double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
        double est_mbps = (data_bw > 0.01) ? data_bw : (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0);
        int rid = pe ? pe->round_id : 0;
        double loss_lo = pe ? pe->loss_lo_ewma : 0.0;
        double loss_thresh = LossThresh(pe, q_stand, est_mbps, pkt_b, jit, rk);
        int denom = std::max(24, ce.bbr_round_acked + ce.bbr_round_lost);
        double round_lr = static_cast<double>(ce.bbr_round_lost) / denom;

        auto wt = GetWirelessThresholds(est_mbps, pkt_b, jit);
        double q_peak_2rtt = pe ? pe->q_recent_max_ms : q_stand;
        bool empty_pipe_2rtt = (q_stand <= rk.wireless_q_scale * std::max(1.5 * wt.t_pkt, 0.60 * jit)) &&
                               (q_peak_2rtt <= rk.wireless_q_scale * std::max(2.5 * wt.t_pkt, 1.20 * jit));

        // Exempt sub-policer non-congestion wireless loss when EITHER:
        //   (a) Pipe is empty over 2 RTTs (q_stand & q_peak_2rtt at serialization floor), OR
        //   (b) Active ECN AQM reports zero congestion AND peak 2-RTT queue is genuinely low
        //       (has_ecn_obs && ecn_ewma < 0.02 && q_stand < 8ms && q_peak_2rtt < 12ms && <= 2 drops):
        //       strictly immune to 250p CoDel buffer overflows while catching 2% wireless drops on CoDel+ECN!
        bool ecn_clean_wireless = (pe && pe->has_ecn_obs && pe->ecn_ewma < 0.02 &&
                                   q_stand < 8.0 && q_peak_2rtt < 12.0 && ce.bbr_round_lost <= 2);
        if (rk.enable_causal_wireless &&
            ((empty_pipe_2rtt && (ce.bbr_round_lost <= 2 || round_lr < 0.08)) || ecn_clean_wireless)) {
            if (pe && now_ms >= ce.policer_until_ms) {
                pe->loss_lo_ewma = std::min(0.10, 0.75 * pe->loss_lo_ewma + 0.25 * std::max(0.018, round_lr));
                pe->loss_lo_ts = now_ms;
            }
            return;
        }

        bool ny_active = (now_ms < ce.bbr_ny_hold_until_ms);
        bool wired_drop = (!rk.enable_causal_wireless || loss_lo < 0.004) && !ny_active;
        bool burst_breach = (!ny_active && ce.bbr_round_lost >= 2 && round_lr >= loss_thresh);
        if ((wired_drop || burst_breach) && (now_ms - ce.last_loss_red_ms) >= rtt_ms) {
            double bw_eff = std::max(0.02, std::min(est_mbps, ce.bbr_bw_lo));
            double min_r = (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : rtt_ms;
            double bdp_p = std::max(4.0, (bw_eff * 125.0 * min_r) / std::max<double>(pkt_b, 1.0));
            ApplyLossBound(ce, ce.cwnd, bw_eff, n_c, now_ms, rid, q_stand, rtt_ms, false,
                           pe ? pe->ecn_ewma : 0.0, bdp_p, pkt_b, coex, rk);
            ce.cwnd = std::max(4.0, std::min(ce.cwnd, ce.bbr_inflight_hi));
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms);
        }
    }
};

// --- P2+ (MP-Copa-SF+) Diagnostic Contender & SP-Copa ---
class MPCopaSFEngine {
  public:
    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      PathStats* pe,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      int n_c,
                      double rwnd_cap) {
        if (now_ms <= ce.last_loss_tick_ms) return;
        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : sf.srtt_ms);
        double min_rtt = std::max(2.0, (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : sf.min_rtt_ms);
        double q_stand = pe ? pe->q_stand_ms : std::max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms);
        double jit = pe ? pe->jitter_ms : 0.5;
        int rid = pe ? pe->round_id : 0;
        double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
        double est_mbps = (data_bw > 0.01) ? data_bw : (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0);
        auto wt = GetWirelessThresholds(est_mbps, pkt_b, jit);
        double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(32.0, 1.25 * rwnd_cap));

        if (pe && pe->leocc_drain_active) {
            if (!ce.has_leocc_saved_cwnd) {
                ce.leocc_saved_cwnd = ce.cwnd;
                ce.has_leocc_saved_cwnd = true;
            }
            ce.cwnd = std::max(4.0, 0.60 * ce.leocc_saved_cwnd);
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / min_rtt);
            return;
        } else if (ce.has_leocc_saved_cwnd) {
            if (!pe || (now_ms - pe->shift_detected_ms) >= 200.0) {
                ce.cwnd = std::max(ce.cwnd, ce.leocc_saved_cwnd);
            }
            ce.has_leocc_saved_cwnd = false;
        }

        double d_band = std::max(1.5 * wt.t_pkt, 0.55 * jit);
        if (rid != ce.copa_last_round_id) {
            if (ce.copa_q_hist.size() >= 4) ce.copa_q_hist.pop_front();
            ce.copa_q_hist.push_back(q_stand);
            if (ce.copa_q_hist.size() >= 4) {
                double q_min4 = *std::min_element(ce.copa_q_hist.begin(), ce.copa_q_hist.end());
                double q_max4 = *std::max_element(ce.copa_q_hist.begin(), ce.copa_q_hist.end());
                if (q_min4 > std::max(d_band + 2.0, 0.15 * q_max4 + 2.0)) {
                    ce.copa_no_drain_rounds += 1;
                } else {
                    ce.copa_no_drain_rounds = 0;
                }
                if (ce.copa_no_drain_rounds >= 3) {
                    ce.copa_comp_mode = true;
                    ce.copa_delta = std::max(0.06, ce.copa_delta * 0.55);
                } else if (ce.copa_no_drain_rounds == 0 && q_stand <= d_band + 1.0) {
                    ce.copa_delta = std::min(0.50, ce.copa_delta * 1.15);
                    if (ce.copa_delta >= 0.45) ce.copa_comp_mode = false;
                }
            }
            int new_dir = (ce.cwnd > ce.copa_last_cwnd) ? 1 : (ce.cwnd < ce.copa_last_cwnd ? -1 : 0);
            if (new_dir != 0 && new_dir == ce.copa_dir) {
                ce.copa_dir_rounds += 1;
                if (ce.copa_dir_rounds >= 2) ce.copa_vel = std::min(16.0, ce.copa_vel * 2.0);
            } else {
                ce.copa_dir = new_dir;
                ce.copa_dir_rounds = 1;
                ce.copa_vel = 1.0;
            }
            ce.copa_last_cwnd = ce.cwnd;
            ce.copa_last_round_id = rid;
        }

        if (ecn_marked && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
            double ecn_f = pe ? pe->ecn_ewma : 0.10;
            double beta_ecn = (ecn_f < 0.28) ? std::pow(0.70, 1.0 + 0.45 * (n_c - 1)) : (n_c == 1 ? 0.76 : 0.62);
            ce.copa_delta = std::min(0.90, ce.copa_delta * 1.40);
            ce.cwnd = std::max(4.0, ce.cwnd * beta_ecn);
            ce.copa_vel = 1.0;
            ce.copa_dir = 0;
            ce.copa_dir_rounds = 0;
            ce.last_ecn_red_ms = now_ms;
        }

        double eff_delta = std::max(0.05 * n_c, ce.copa_delta * n_c);
        double q_target = d_band + std::max(2.0 * wt.t_pkt, 2.5) / eff_delta;
        bool cwnd_lim = (sf.inflight + 4 >= 0.70 * ce.cwnd) || ce.cwnd <= 20.0;
        if (ce.cwnd < ce.ssthresh && q_stand < std::max(wt.q_cong, 0.25 * min_rtt)) {
            if (cwnd_lim) ce.cwnd = std::min(cwnd_max, ce.cwnd + 1.0 / n_c);
        } else {
            if (ce.cwnd < ce.ssthresh) ce.ssthresh = ce.cwnd;
            double step_up = std::min(0.5, ce.copa_vel / std::max(eff_delta * ce.cwnd, 1.0));
            double step_dn = std::min(0.12, std::min(4.0, ce.copa_vel) / std::max(eff_delta * ce.cwnd, 1.0));
            if (q_stand <= q_target) {
                if (cwnd_lim) ce.cwnd = std::min(cwnd_max, ce.cwnd + step_up);
            } else {
                ce.cwnd = std::max(4.0, ce.cwnd - step_dn);
            }
        }
        double pace_gain = (ce.cwnd < ce.ssthresh && q_stand <= d_band) ? 1.5 : 1.05;
        double eff_rtt = std::max(2.0, min_rtt + q_stand);
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, pace_gain * (ce.cwnd * pkt_b) / eff_rtt);
        ce.target_media_bps = (ce.cwnd * pkt_b * 8.0) / (eff_rtt / 1000.0);
    }

    static void OnLoss(SubflowCcState& ce, PathStats* pe, double now_ms, double tx_ms, uint32_t pkt_b, int n_c) {
        ce.last_loss_tick_ms = now_ms;
        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : 40.0);
        double q_stand = pe ? pe->q_stand_ms : 0.0;
        double q_peak = pe ? pe->q_recent_max_ms : q_stand;
        double jit = pe ? pe->jitter_ms : 0.5;
        double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
        double est_mbps = (data_bw > 0.01) ? data_bw : (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0);
        auto wt = GetWirelessThresholds(est_mbps, pkt_b, jit);
        bool sent_after = (tx_ms < 0.0 || tx_ms > ce.last_loss_red_ms);
        if (!sent_after || (now_ms - ce.last_loss_red_ms) < rtt_ms) return;
        if (q_stand <= std::max(1.5 * wt.t_pkt, 0.60 * jit) && q_peak <= std::max(3.0 * wt.t_pkt, 1.20 * jit)) return;
        double beta = (n_c == 1) ? 0.72 : 0.60;
        ce.cwnd = std::max(4.0, ce.cwnd * beta);
        ce.ssthresh = ce.cwnd;
        ce.copa_delta = std::min(0.75, ce.copa_delta * 1.35);
        ce.copa_vel = 1.0;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms);
    }
};

// --- Draft-Exact IETF BBRv3 (draft-ietf-ccwg-bbr: LossThresh=2%, Beta=0.7, ECN=0.5) ---
class DraftBBRv3Engine {
  public:
    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      PathStats* pe,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      double rwnd_cap) {
        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : sf.srtt_ms);
        double min_rtt = std::max(2.0, (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : sf.min_rtt_ms);
        int rid = pe ? pe->round_id : 0;
        double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
        double est_mbps = (data_bw > 0.01) ? data_bw : (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0);
        double bw_eff = std::max(0.02, std::min(est_mbps, ce.bbr_bw_lo));
        double bw_b_ms = bw_eff * 125.0;
        double bdp_pkts = std::max(4.0, (bw_b_ms * min_rtt) / std::max<double>(pkt_b, 1.0));
        double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(32.0, 1.25 * rwnd_cap));

        if (ce.bbr_next_probe_rtt_ms < 0.0) ce.bbr_next_probe_rtt_ms = now_ms + 10000.0;
        ce.bbr_round_acked += 1;
        if (ecn_marked) ce.bbr_round_ecn += 1;

        if (rid != ce.bbr_last_round_id) {
            int tot_r = std::max(1, ce.bbr_round_acked + ce.bbr_round_lost);
            double loss_r = static_cast<double>(ce.bbr_round_lost) / tot_r;
            double ecn_r = static_cast<double>(ce.bbr_round_ecn) / tot_r;
            // Authentic draft-ietf-ccwg-bbr semantics:
            //   - STARTUP exits to DRAIN on >= 6 loss events with loss_r >= 2% (never single isolated drop!)
            //   - ProbeBW adapts inflight_hi ONLY in PROBE_BW_UP on loss_r >= 2% (or severe >= 8% burst),
            //     never ratcheting inflight_hi to 4 pkts on isolated 1%-3% wireless drops in CRUISE/DOWN!
            //   - EcnThresh = 50% (reproduces Zeynali ANRW'24 classic ECN behavior authentically!)
            if (ce.bbr_mode == BbrMode::STARTUP && ce.bbr_round_lost >= 6 && loss_r >= 0.02 && !ce.bbr_round_reduced) {
                ce.bbr_inflight_hi = std::max(4.0, std::max<double>(sf.inflight, ce.cwnd) * 0.70);
                ce.bbr_mode = BbrMode::DRAIN;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
                ce.bbr_round_reduced = true;
                ce.last_loss_red_ms = now_ms;
            } else if (ce.bbr_mode != BbrMode::STARTUP && tot_r >= 16 && !ce.bbr_round_reduced &&
                       ((ce.bbr_mode == BbrMode::PROBE_BW_UP && loss_r >= 0.02 && ce.bbr_round_lost >= 2) ||
                        (loss_r >= 0.08 && ce.bbr_round_lost >= 3))) {
                ce.bbr_inflight_hi = std::max(4.0, std::min(ce.bbr_inflight_hi, std::max<double>(sf.inflight, ce.cwnd)) * 0.70);
                ce.bbr_bw_lo = std::max(0.02, std::min(ce.bbr_bw_lo, bw_eff) * 0.70);
                ce.bbr_round_reduced = true;
                ce.last_loss_red_ms = now_ms;
                if (ce.bbr_mode == BbrMode::PROBE_BW_UP) {
                    ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
                    ce.bbr_phase_start_ms = now_ms;
                    ce.bbr_phase_round = rid;
                }
            } else if (ecn_r >= 0.50) {
                double beta_e = std::max(0.70, 1.0 - 0.5 * ecn_r);
                ce.bbr_inflight_hi = std::max(4.0, std::min(ce.bbr_inflight_hi, std::max<double>(sf.inflight, ce.cwnd)) * beta_e);
                ce.bbr_bw_lo = std::max(0.02, std::min(ce.bbr_bw_lo, bw_eff) * beta_e);
                ce.bbr_round_reduced = true;
            }
            if (ce.bbr_mode == BbrMode::STARTUP) {
                if (data_bw >= 1.25 * ce.bbr_full_bw && data_bw > 0.01) {
                    ce.bbr_full_bw = data_bw;
                    ce.bbr_full_bw_cnt = 0;
                } else if (data_bw > 0.01) {
                    ce.bbr_full_bw_cnt += 1;
                }
                if (ce.bbr_full_bw_cnt >= 3) {
                    ce.bbr_mode = BbrMode::DRAIN;
                    ce.bbr_phase_start_ms = now_ms;
                    ce.bbr_phase_round = rid;
                }
            }
            ce.bbr_last_round_id = rid;
            ce.bbr_round_acked = 0;
            ce.bbr_round_lost = 0;
            ce.bbr_round_raw_lost = 0;
            ce.bbr_round_ecn = 0;
            ce.bbr_round_reduced = false;
        }

        if (ce.bbr_mode == BbrMode::DRAIN) {
            if (sf.inflight <= bdp_pkts || (now_ms - ce.bbr_phase_start_ms) >= 1.5 * min_rtt) {
                ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                ce.bbr_phase_start_ms = now_ms;
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_DOWN) {
            if (sf.inflight <= bdp_pkts || (now_ms - ce.bbr_phase_start_ms) >= min_rtt) {
                ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_CRUISE) {
            if ((now_ms - ce.bbr_phase_start_ms) >= std::max(4.0 * min_rtt, 160.0)) {
                ce.bbr_mode = BbrMode::PROBE_BW_REFILL;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_REFILL) {
            if ((rid - ce.bbr_phase_round) >= 1) {
                ce.bbr_mode = BbrMode::PROBE_BW_UP;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_phase_round = rid;
                if (std::isfinite(ce.bbr_inflight_hi)) ce.bbr_inflight_hi += std::max(2.0, 0.25 * bdp_pkts);
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_BW_UP) {
            double up_t = std::min(1.25 * bdp_pkts, ce.bbr_inflight_hi);
            if ((now_ms - ce.bbr_phase_start_ms) >= min_rtt && (sf.inflight >= up_t || (now_ms - ce.bbr_phase_start_ms) >= 2.0 * min_rtt)) {
                ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
                ce.bbr_phase_start_ms = now_ms;
            }
        }
        if (ce.bbr_mode != BbrMode::STARTUP && ce.bbr_mode != BbrMode::PROBE_RTT && now_ms >= ce.bbr_next_probe_rtt_ms) {
            ce.bbr_mode = BbrMode::PROBE_RTT;
            ce.bbr_phase_start_ms = now_ms;
        } else if (ce.bbr_mode == BbrMode::PROBE_RTT && (now_ms - ce.bbr_phase_start_ms) >= 200.0) {
            ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
            ce.bbr_phase_start_ms = now_ms;
            ce.bbr_next_probe_rtt_ms = now_ms + 10000.0;
        }

        double p_gain = 1.0, c_gain = 2.0;
        if (ce.bbr_mode == BbrMode::STARTUP) { p_gain = 2.77; c_gain = 2.0; }
        else if (ce.bbr_mode == BbrMode::DRAIN) { p_gain = 0.35; c_gain = 2.0; }
        else if (ce.bbr_mode == BbrMode::PROBE_BW_DOWN) { p_gain = 0.90; c_gain = 2.0; }
        else if (ce.bbr_mode == BbrMode::PROBE_BW_UP) { p_gain = 1.25; c_gain = 2.0; }
        else if (ce.bbr_mode == BbrMode::PROBE_RTT) { p_gain = 0.75; c_gain = 0.5; }

        double min_rate = std::max(1.0, (2.0 * pkt_b) / rtt_ms);
        if (ce.bbr_mode == BbrMode::STARTUP) {
            ce.cwnd = std::min(cwnd_max, ce.cwnd + 1.0);
            ce.rate_b_ms = std::max(min_rate, std::max(bw_b_ms * p_gain, (ce.cwnd * pkt_b) / rtt_ms * 1.5));
        } else {
            double tc = std::min(cwnd_max, std::max(4.0, c_gain * bdp_pkts));
            if (std::isfinite(ce.bbr_inflight_hi)) tc = std::min(tc, std::max(4.0, ce.bbr_inflight_hi));
            ce.cwnd = (ce.cwnd < tc) ? std::min(cwnd_max, ce.cwnd + 1.0) : std::max(4.0, 0.85 * ce.cwnd + 0.15 * tc);
            ce.rate_b_ms = std::max(min_rate, (data_bw > 0.01 ? (p_gain * bw_b_ms) : ((ce.cwnd * pkt_b) / rtt_ms)));
        }
    }

    static void OnLoss(SubflowCcState& ce, double tx_ms) {
        if (tx_ms < 0.0 || tx_ms > ce.last_loss_red_ms) {
            ce.bbr_round_lost += 1;
        }
    }
};

// --- v2.1 Coupled-CUBIC Baseline (predecessor comparison) ---
class V21CoupledCubicEngine {
  public:
    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      PathStats* pe,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      int n_c,
                      double rwnd_cap) {
        if (now_ms <= ce.last_loss_tick_ms) return;
        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : sf.srtt_ms);
        double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(32.0, 1.25 * rwnd_cap));
        bool cwnd_lim = (sf.inflight + 4 >= 0.70 * ce.cwnd) || ce.cwnd <= 20.0;

        if (ecn_marked && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
            ce.w_max = ce.cwnd;
            ce.ssthresh = std::max(4.0, ce.cwnd * 0.70);
            ce.cwnd = ce.ssthresh;
            ce.cubic_epoch_ms = -1.0;
            ce.last_ecn_red_ms = now_ms;
        } else if (ce.cwnd < ce.ssthresh) {
            if (cwnd_lim) ce.cwnd = std::min(cwnd_max, ce.cwnd + 1.0 / n_c);
        } else {
            double c_cub = 0.4 / std::pow(static_cast<double>(n_c), 3.5);
            double beta = 0.70;
            if (ce.cubic_epoch_ms < 0.0) {
                ce.cubic_epoch_ms = now_ms;
                if (ce.cwnd < ce.w_max) {
                    ce.cubic_k = std::cbrt((ce.w_max - ce.cwnd) / std::max(c_cub, 1e-6));
                    ce.cubic_origin = ce.w_max;
                } else {
                    ce.cubic_k = 0.0;
                    ce.cubic_origin = ce.cwnd;
                }
                ce.w_tcp = ce.cwnd;
            }
            if (cwnd_lim) {
                double t_s = std::max(0.0, (now_ms - ce.cubic_epoch_ms) / 1000.0);
                double rtt_s = std::max(0.002, rtt_ms / 1000.0);
                double dt_k = t_s + rtt_s - ce.cubic_k;
                double w_cub = c_cub * (dt_k * dt_k * dt_k) + ce.cubic_origin;
                double alpha_tcp = (3.0 * (1.0 - beta) / (1.0 + beta)) / (static_cast<double>(n_c) * n_c);
                ce.w_tcp += alpha_tcp / std::max(ce.cwnd, 1.0);
                double target = std::max(w_cub, ce.w_tcp);
                double delta = std::max(0.0, std::min(0.5, (target - ce.cwnd) / std::max(ce.cwnd, 1.0)));
                ce.cwnd = std::min(cwnd_max, std::max(4.0, ce.cwnd + std::max(delta, 0.01 / std::max(ce.cwnd, 1.0))));
            }
        }
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, 1.05 * (ce.cwnd * pkt_b) / rtt_ms);
    }

    static void OnLoss(SubflowCcState& ce, PathStats* pe, double now_ms, double tx_ms, uint32_t pkt_b) {
        ce.last_loss_tick_ms = now_ms;
        double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : 40.0);
        if ((tx_ms >= 0.0 && tx_ms <= ce.last_loss_red_ms) || (now_ms - ce.last_loss_red_ms) < rtt_ms) return;
        double q_ms = pe ? pe->q_ewma_ms : 10.0;
        if (q_ms < 2.2 && (!pe || pe->ecn_ewma < 0.02)) {
            ce.cwnd = std::max(4.0, ce.cwnd * 0.96);  // v2.1 heuristic wireless backoff
            ce.last_loss_red_ms = now_ms;
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms);
            return;
        }
        ce.w_max = (ce.cwnd < ce.w_max) ? (ce.cwnd * 0.85) : ce.cwnd;
        ce.ssthresh = std::max(4.0, ce.cwnd * 0.70);
        ce.cwnd = ce.ssthresh;
        ce.cubic_epoch_ms = -1.0;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms);
    }
};

// --- True Khalili CoNEXT 2012 OLIA (Used by BOTH MPQUIC-OLIA & External-OLIA Adapter Seam!) ---
class OliaEngine {
  public:
    static void OnAck(int pid,
                      SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      const std::vector<int>& coupled_group,
                      const std::unordered_map<int, SubflowCcState>& all_cc,
                      const std::unordered_map<int, double>& all_rtts,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      double rwnd_cap) {
        if (now_ms <= ce.last_loss_tick_ms) return;
        ce.olia_bytes_since_loss += pkt_b;
        double rtt_ms = std::max(2.0, sf.srtt_ms);
        double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(32.0, 1.25 * rwnd_cap));
        if (ecn_marked && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
            ce.olia_prev_loss_bytes = std::max<uint64_t>(pkt_b, ce.olia_bytes_since_loss);
            ce.olia_bytes_since_loss = 0;
            ce.ssthresh = std::max(4.0, 0.5 * ce.cwnd);
            ce.cwnd = ce.ssthresh;
            ce.last_ecn_red_ms = now_ms;
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, 1.05 * (ce.cwnd * pkt_b) / rtt_ms);
            return;
        }
        bool cwnd_lim = (sf.inflight + 4 >= 0.70 * ce.cwnd) || ce.cwnd <= 16.0;
        if (ce.cwnd < ce.ssthresh) {
            if (cwnd_lim) ce.cwnd = std::min(cwnd_max, ce.cwnd + 1.0);
        } else if (cwnd_lim) {
            // Exact Khalili OLIA coupling over coupled_group (either all paths for MPQUIC-OLIA,
            // or strictly SBD-confirmed peers for SAPEX-v3 External-OLIA Adapter!)
            double sum_w_over_r = 0.0;
            double max_w = ce.cwnd;
            double best_metric = -1.0;
            int best_p = pid;
            for (int q : coupled_group) {
                auto it = all_cc.find(q);
                if (it == all_cc.end()) continue;
                double wq = std::max(2.0, it->second.cwnd);
                double rq = std::max(0.002, (all_rtts.count(q) ? all_rtts.at(q) : rtt_ms) / 1000.0);
                sum_w_over_r += wq / rq;
                if (wq > max_w) max_w = wq;
                double lq = static_cast<double>(std::max<uint64_t>(pkt_b, std::max(it->second.olia_bytes_since_loss, it->second.olia_prev_loss_bytes)));
                double m = (lq * lq) / rq;
                if (m > best_metric) {
                    best_metric = m;
                    best_p = q;
                }
            }
            double r_s = std::max(0.002, rtt_ms / 1000.0);
            double denom = std::max(1e-6, sum_w_over_r * sum_w_over_r);
            double term1 = (ce.cwnd / (r_s * r_s)) / denom;
            double alpha = 0.0;
            int n_g = static_cast<int>(coupled_group.size());
            if (n_g > 1) {
                if (pid == best_p && ce.cwnd < max_w) alpha = 1.0 / n_g;
                else if (pid != best_p && ce.cwnd >= 0.98 * max_w) alpha = -1.0 / n_g;
            }
            double inc = std::max(0.0, term1 + alpha / std::max(ce.cwnd, 1.0));
            ce.cwnd = std::min(cwnd_max, ce.cwnd + std::min(1.0, inc));
        }
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, 1.08 * (ce.cwnd * pkt_b) / rtt_ms);
    }

    static void OnLoss(SubflowCcState& ce, double rtt_ms, double now_ms, double tx_ms, uint32_t pkt_b) {
        ce.last_loss_tick_ms = now_ms;
        double r = std::max(2.0, rtt_ms);
        if ((tx_ms >= 0.0 && tx_ms <= ce.last_loss_red_ms) || (now_ms - ce.last_loss_red_ms) < r) return;
        ce.olia_prev_loss_bytes = std::max<uint64_t>(pkt_b, ce.olia_bytes_since_loss);
        ce.olia_bytes_since_loss = 0;
        ce.ssthresh = std::max(4.0, 0.5 * ce.cwnd);
        ce.cwnd = ce.ssthresh;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = std::max((2.0 * pkt_b) / r, (ce.cwnd * pkt_b) / r);
    }
};

// --- C4 Scavenger: True Proportional LEDBAT++ ---
inline void ApplyLedbatAck(SubflowCcState& ce,
                           const SubflowRuntime& sf,
                           const PathStats* pe,
                           double now_ms,
                           uint32_t pkt_b,
                           int n_c,
                           double rwnd_cap,
                           const TrafficProfile& profile) {
    if (now_ms <= ce.last_loss_tick_ms) return;
    double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : sf.srtt_ms);
    double base_rtt = std::max(2.0, (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : sf.min_rtt_ms);
    double qd = pe ? pe->q_stand_ms : std::max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms);
    double jit = pe ? pe->jitter_ms : 0.5;
    bool ecn_now = pe && pe->last_ack_ecn;
    double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
    double t_pkt_l = PktSerMs(data_bw > 0.01 ? data_bw : 50.0, pkt_b);
    double target = std::min(profile.yield_target_ms, std::max({3.0 * t_pkt_l, 1.5 * jit, 0.14 * base_rtt}));
    double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(16.0, 1.1 * rwnd_cap));
    double min_rate = std::max(1.0, (2.0 * pkt_b) / rtt_ms);

    if (ce.ledbat_next_slowdown_ms < 0.0) ce.ledbat_next_slowdown_ms = now_ms + 4500.0;
    if (now_ms >= ce.ledbat_next_slowdown_ms && now_ms >= ce.ledbat_slowdown_until_ms) {
        ce.ledbat_saved_ssthresh = std::max(4.0, ce.cwnd);
        ce.cwnd = 2.0;
        ce.ledbat_slowdown_until_ms = now_ms + 2.0 * rtt_ms;
        ce.ledbat_ramp_start_ms = ce.ledbat_slowdown_until_ms;
        ce.ledbat_next_slowdown_ms = now_ms + 12000.0;
        ce.rate_b_ms = min_rate;
        return;
    }
    if (now_ms < ce.ledbat_slowdown_until_ms) {
        ce.cwnd = 2.0;
        ce.rate_b_ms = min_rate;
        return;
    }
    if (ce.ledbat_saved_ssthresh > 0.0 && ce.cwnd >= ce.ledbat_saved_ssthresh) {
        double ramp_dur = std::max(300.0, now_ms - ce.ledbat_ramp_start_ms);
        ce.ledbat_next_slowdown_ms = now_ms + 9.0 * ramp_dur;
        ce.ledbat_saved_ssthresh = 0.0;
    }

    if (ecn_now && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
        ce.cwnd = std::max(2.0, ce.cwnd * 0.50);
        ce.ssthresh = ce.cwnd;
        ce.last_ecn_red_ms = now_ms;
        ce.rate_b_ms = std::max(min_rate, (ce.cwnd * pkt_b) / rtt_ms);
        return;
    }

    double gain = std::min(0.50, 1.0 / std::min(16.0, std::max(2.0, std::ceil(2.0 * target / base_rtt))));
    bool cwnd_lim = (sf.inflight + 4 >= 0.70 * ce.cwnd) || ce.cwnd <= 12.0;
    double off_target = (target - qd) / std::max(1.0, target);
    if (off_target > 0.0) {
        if (cwnd_lim) {
            bool in_ss = (ce.cwnd < std::max(ce.ssthresh, ce.ledbat_saved_ssthresh)) && (qd < 0.72 * target);
            if (in_ss) {
                ce.cwnd = std::min(cwnd_max, ce.cwnd + (0.85 * off_target) / n_c);
            } else {
                if (ce.cwnd < ce.ssthresh) ce.ssthresh = ce.cwnd;
                ce.cwnd = std::min(cwnd_max, ce.cwnd + (gain * off_target / std::max(ce.cwnd, 1.0)) / n_c);
            }
        }
    } else {
        if (ce.cwnd < ce.ssthresh) ce.ssthresh = ce.cwnd;
        double f_dec = std::min(2.0, 2.0 * (-off_target));
        double dec_step = std::max(f_dec / std::max(ce.cwnd, 1.0), 0.04 * (-off_target));
        ce.cwnd = std::max(2.0, ce.cwnd - std::min(0.25 * ce.cwnd, dec_step));
    }
    ce.rate_b_ms = std::max(min_rate, (ce.cwnd * pkt_b) / rtt_ms);
}

inline void ApplyLedbatLoss(SubflowCcState& ce, const PathStats* pe, double now_ms, double tx_ms, uint32_t pkt_b) {
    ce.last_loss_tick_ms = now_ms;
    bool sent_after = (tx_ms < 0.0 || tx_ms > ce.last_loss_red_ms);
    double rtt_ms = std::max(2.0, pe ? pe->srtt_ms : 40.0);
    if (sent_after && (now_ms - ce.last_loss_red_ms) >= rtt_ms) {
        ce.cwnd = std::max(2.0, ce.cwnd * 0.50);
        ce.ssthresh = ce.cwnd;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, (ce.cwnd * pkt_b) / rtt_ms);
    }
}

// ---------------------------------------------------------------------------
// 7. Unified SAPEX-NG v3.2 Controller (Path-Count Agnostic, N=1..2880+)
// ---------------------------------------------------------------------------

struct ProbeOrder {
    int path_id = -1;
    bool packet_pair = false;
    uint32_t pair_size = 512;
};

struct ControllerConfig {
    CcEngineType cc_engine = CcEngineType::P1_MPBBRv3Q;
    TrafficClass traffic_class = TrafficClass::Auto;
    CoexistenceProfile coex_profile = CoexistenceProfile::Auto;
    int k_max = 4;
    int candidate_cap = 512;
    bool allow_rx_ts = true;
    bool allow_ecn = true;
    bool allow_peer_coop = true;
    bool l4s_capable = false;
    bool enable_lockin = true;
    bool enable_scmp = false;  // Zero-trust default!
    double t_curate_ms = 1500.0;
    double expiry_drain_ms = 1500.0;
    double kappa = 0.22;
    double b_slew = 0.22;
    uint32_t seed = 42;
    ResearchKnobs rk;
};

class SapexV3Controller {
  public:
    ControllerConfig cfg;
    ScaleFreeInterfaceGraph graph;

    std::unordered_map<int, ScionPathInfo> path_catalog;
    std::vector<int> all_candidate_ids;
    std::vector<int> stratified_ids;
    std::vector<ScionEdge> cached_all_edges;
    std::set<ScionEdge> cached_e_bridge;
    bool stratified_valid = false;

    std::vector<int> working_set;
    int anchor_id = -1;
    std::unordered_map<int, double> weights;
    std::unordered_map<int, double> rates;
    std::unordered_map<int, SubflowCcState> cc_state;
    std::set<ScionEdge> e_bridge;

    double last_curate_ms = -1e9;
    double last_wf_ms = -1e9;
    int n_cands = 1;
    double cb_scale = 1.0;
    double cb_overload_since_ms = -1.0;
    double cb_last_step_ms = -1e9;

    std::vector<std::vector<int>> H8;
    std::vector<std::vector<int>> H16;

    explicit SapexV3Controller(const ControllerConfig& c)
        : cfg(c),
          graph(c.seed, c.allow_rx_ts, c.allow_ecn, c.allow_peer_coop),
          H8(SylvesterHadamard(8)),
          H16(SylvesterHadamard(16)) {
        graph.enable_leocc = c.rk.enable_leocc;
    }

    void SetPaths(const std::vector<ScionPathInfo>& paths) {
        path_catalog.clear();
        all_candidate_ids.clear();
        std::unordered_set<ScionEdge, ScionEdgeHash> edge_set;
        for (auto p : paths) {
            p.Finalize();
            for (const auto& de : p.dir_edges) edge_set.insert(de);
            all_candidate_ids.push_back(p.path_id);
            path_catalog.emplace(p.path_id, std::move(p));
        }
        cached_all_edges.assign(edge_set.begin(), edge_set.end());
        cached_e_bridge.clear();
        if (!all_candidate_ids.empty()) {
            const auto& u0 = path_catalog.at(all_candidate_ids[0]).undir_edges;
            cached_e_bridge.insert(u0.begin(), u0.end());
            for (size_t i = 1; i < all_candidate_ids.size() && !cached_e_bridge.empty(); ++i) {
                std::set<ScionEdge> nxt;
                for (const auto& ue : path_catalog.at(all_candidate_ids[i]).undir_edges) {
                    if (cached_e_bridge.count(ue)) nxt.insert(ue);
                }
                cached_e_bridge = std::move(nxt);
            }
        }
        e_bridge = cached_e_bridge;
        stratified_valid = false;
        n_cands = static_cast<int>(all_candidate_ids.size());

        // Prune removed PathIDs from active state (matches Go SetPaths)
        if (!working_set.empty()) {
            std::vector<int> pruned;
            pruned.reserve(working_set.size());
            for (int wp : working_set) {
                if (path_catalog.count(wp)) pruned.push_back(wp);
            }
            working_set = std::move(pruned);
        }
        if (!path_catalog.count(anchor_id)) {
            anchor_id = working_set.empty() ? -1 : working_set[0];
        }
        for (auto it = weights.begin(); it != weights.end(); ) {
            if (!path_catalog.count(it->first)) it = weights.erase(it);
            else ++it;
        }
        for (auto it = rates.begin(); it != rates.end(); ) {
            if (!path_catalog.count(it->first)) it = rates.erase(it);
            else ++it;
        }
        if (graph.has_active_lockin) {
            for (int lp : graph.active_lockin.paths) {
                if (!path_catalog.count(lp)) {
                    graph.has_active_lockin = false;
                    break;
                }
            }
        }
    }

    double PriorD0(const ScionPathInfo& p) const {
        if (p.static_latency_ms > 0.0) return std::max(1.0, p.static_latency_ms);
        return std::max(5.0, 8.0 * std::max<size_t>(1, p.dir_edges.size()));
    }

    TrafficProfile ResolveProfile(bool is_cbr, bool has_deadline, uint64_t rem_pkts, uint64_t sent_pkts, uint32_t pkt_bytes) const {
        if (cfg.traffic_class != TrafficClass::Auto) return GetTrafficProfile(cfg.traffic_class);
        if (is_cbr) return GetTrafficProfile(TrafficClass::ConstantRate);
        if (has_deadline) return GetTrafficProfile(TrafficClass::RealtimeMedia);
        double bdp_est = 60.0;
        if (anchor_id >= 0) {
            auto it = graph.path_stats.find(anchor_id);
            if (it != graph.path_stats.end() && it->second.bw_measured) {
                double rtt_e = it->second.min_rtt_win.HasVal() ? it->second.min_rtt_win.Value() : it->second.srtt_ms;
                bdp_est = std::max(20.0, (it->second.bw_mbps * 125.0 * rtt_e) / std::max<uint32_t>(pkt_bytes, 1));
            }
        }
        if (rem_pkts > 0 && rem_pkts <= static_cast<uint64_t>(std::max(80.0, 1.5 * bdp_est)) &&
            sent_pkts < static_cast<uint64_t>(2.0 * bdp_est)) {
            return GetTrafficProfile(TrafficClass::Interactive);
        }
        return GetTrafficProfile(TrafficClass::Bulk);
    }

    // Pure O(1) fast path for N=1!
    std::vector<ProbeOrder> SelectPathWeights(double now_ms,
                                              bool is_cbr,
                                              bool has_deadline,
                                              double cbr_demand_mbps,
                                              uint32_t rwnd_pkts,
                                              uint32_t pkt_bytes,
                                              uint64_t sent_pkts,
                                              uint64_t rem_pkts,
                                              uint64_t shadow_bytes_sent,
                                              const std::unordered_map<int, SubflowRuntime>& sfs) {
        std::vector<ProbeOrder> probes;
        if (all_candidate_ids.empty()) {
            weights.clear();
            return probes;
        }

        // Single-path modes (Draft BBRv3 SP, SP-Copa) & N=1 TRUE O(1) FAST PATH!
        bool sp_only = (cfg.cc_engine == CcEngineType::Draft_BBRv3_SP || cfg.cc_engine == CcEngineType::Copa_SP);
        if (all_candidate_ids.size() == 1 || sp_only) {
            int p0 = all_candidate_ids[0];
            const auto& pi = path_catalog.at(p0);
            if (now_ms >= pi.expiry_ms) {
                weights.clear();
                return probes;
            }
            auto wit = weights.find(p0);
            if (anchor_id != p0 || weights.size() != 1 || wit == weights.end() || wit->second != 1.0) {
                anchor_id = p0;
                working_set = {p0};
                weights.clear();
                weights[p0] = 1.0;
                n_cands = 1;
            }
            return probes;
        }

        // Static diverse multipath baseline (MPQUIC-OLIA): greedy static edge-disjoint initial set
        // (matching SCION static-diversity practice, no active probing / no Lock-In), respecting quarantine!
        if (cfg.cc_engine == CcEngineType::MPQUIC_OLIA) {
            if (working_set.empty() && !all_candidate_ids.empty()) {
                int k = std::min<int>(cfg.k_max, static_cast<int>(all_candidate_ids.size()));
                working_set.push_back(all_candidate_ids[0]);
                std::set<ScionEdge> used_e;
                for (const auto& ue : path_catalog.at(all_candidate_ids[0]).undir_edges) {
                    if (!cached_e_bridge.count(ue)) used_e.insert(ue);
                }
                while (static_cast<int>(working_set.size()) < k) {
                    int best_p = -1;
                    int best_ov = 1e9;
                    for (int pid : all_candidate_ids) {
                        if (std::find(working_set.begin(), working_set.end(), pid) != working_set.end()) continue;
                        int ov = 0;
                        for (const auto& ue : path_catalog.at(pid).undir_edges) {
                            if (!cached_e_bridge.count(ue) && used_e.count(ue)) ++ov;
                        }
                        if (ov < best_ov) { best_ov = ov; best_p = pid; if (ov == 0) break; }
                    }
                    if (best_p < 0) break;
                    working_set.push_back(best_p);
                    for (const auto& ue : path_catalog.at(best_p).undir_edges) {
                        if (!cached_e_bridge.count(ue)) used_e.insert(ue);
                    }
                }
                anchor_id = working_set[0];
            }
            weights.clear();
            int live_cnt = 0;
            for (int pid : working_set) {
                const auto& pi = path_catalog.at(pid);
                if (now_ms < pi.expiry_ms && !graph.IsPathQuarantined(pi, now_ms)) ++live_cnt;
            }
            for (int pid : working_set) {
                const auto& pi = path_catalog.at(pid);
                if (now_ms < pi.expiry_ms && !graph.IsPathQuarantined(pi, now_ms)) {
                    weights[pid] = 1.0 / std::max(1, live_cnt);
                }
            }
            return probes;
        }

        const auto& cands = GetStratified();
        n_cands = static_cast<int>(cands.size());
        TrafficProfile profile = ResolveProfile(is_cbr, has_deadline, rem_pkts, sent_pkts, pkt_bytes);

        // Fast-path check: on steady-state 200ms ticks when working_set is healthy and neither
        // curation nor shadow probing is due, operate in O(K) (~4 us even at N=500+ paths!)
        bool ws_healthy = !working_set.empty();
        if (ws_healthy) {
            for (int wp : working_set) {
                const auto& pi = path_catalog.at(wp);
                if (now_ms >= pi.expiry_ms || (pi.expiry_ms - now_ms) <= cfg.expiry_drain_ms ||
                    graph.IsPathQuarantined(pi, now_ms)) {
                    ws_healthy = false;
                    break;
                }
            }
        }
        bool curate_due = (!ws_healthy) || ((now_ms - last_curate_ms) >= cfg.t_curate_ms);
        bool probe_due = (cands.size() > working_set.size()) && (now_ms >= graph.next_probe_allowed_ms);

        if (!curate_due && !probe_due) {
            double bw_ref_ws = graph.ReferenceBwMbps(now_ms, &working_set);
            bool has_diff_ws = graph.HasBwDifferentiation(now_ms, &working_set);
            int anc = working_set[0];
            std::vector<int> admitted = {anc};
            if (profile.name == "interactive") {
                auto it_a = graph.path_stats.find(anc);
                if (it_a != graph.path_stats.end() && it_a->second.verified &&
                    (it_a->second.q_stand_ms > 15.0 || it_a->second.loss_ewma > 0.01)) {
                    for (size_t i = 1; i < working_set.size(); ++i) {
                        int pid = working_set[i];
                        auto lit = graph.latent_pairs.find(PathPairKey(anc, pid));
                        if (lit != graph.latent_pairs.end() && now_ms < lit->second) continue;
                        if (PassesRwndGate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs)) { admitted.push_back(pid); break; }
                    }
                }
            } else {
                for (size_t i = 1; i < working_set.size(); ++i) {
                    int pid = working_set[i];
                    auto pit = graph.path_stats.find(pid);
                    if (!is_cbr && rwnd_pkts > 0 && (pit == graph.path_stats.end() || !pit->second.verified)) continue;
                    if (PassesRwndGate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs)) admitted.push_back(pid);
                }
            }
            double demand = cbr_demand_mbps;
            double floor_f = 0.003;
            if (!is_cbr) {
                double tot_bms = 0.0;
                for (int pid : admitted) {
                    auto it = cc_state.find(pid);
                    if (it != cc_state.end()) tot_bms += it->second.rate_b_ms;
                }
                demand = std::max(0.5, tot_bms * 8.0 / 1000.0);
                floor_f = 0.01;
            }
            SolveWaterfill(admitted, now_ms, demand, floor_f, profile, bw_ref_ws, has_diff_ws);
            StepLockIn(admitted, now_ms);
            return probes;
        }

        std::vector<int> non_expired, healthy;
        std::unordered_set<int> draining;
        non_expired.reserve(cands.size());
        healthy.reserve(cands.size());
        for (int pid : cands) {
            const auto& pi = path_catalog.at(pid);
            if (now_ms >= pi.expiry_ms) continue;
            if ((pi.expiry_ms - now_ms) <= cfg.expiry_drain_ms) draining.insert(pid);
            non_expired.push_back(pid);
            if (!graph.IsPathQuarantined(pi, now_ms)) healthy.push_back(pid);
        }
        if (healthy.empty()) {
            if (non_expired.empty()) {
                weights.clear();
                return probes;
            }
            int best_p = non_expired[0];
            double best_exp = graph.PathQuarantineExpiry(path_catalog.at(best_p), now_ms);
            for (size_t i = 1; i < non_expired.size(); ++i) {
                double ex = graph.PathQuarantineExpiry(path_catalog.at(non_expired[i]), now_ms);
                if (ex < best_exp) { best_exp = ex; best_p = non_expired[i]; }
            }
            healthy.push_back(best_p);
        }

        double bw_ref = graph.ReferenceBwMbps(now_ms, &healthy);
        bool has_diff = graph.HasBwDifferentiation(now_ms, &healthy);

        // Only pre-score all healthy candidates when curation is actually running!
        std::unordered_map<int, ScaleFreeInterfaceGraph::PotentialResult> scored;
        bool needs_curate = curate_due;
        if (!needs_curate) {
            for (int wp : working_set) {
                if (draining.count(wp)) { needs_curate = true; break; }
            }
        }
        if (needs_curate) {
            // Only skip scoring unverified paths when pool > k_eff AND at least one non-draining
            // healthy path is verified (guarantees Curate() never encounters an unscored path!).
            int k_eff_chk = std::min(cfg.k_max, profile.max_k_cap);
            int non_drain_cnt = 0;
            bool any_ver_nd = false;
            for (int pid : healthy) {
                if (!draining.count(pid)) {
                    ++non_drain_cnt;
                    auto pit = graph.path_stats.find(pid);
                    if (pit != graph.path_stats.end() && pit->second.verified) any_ver_nd = true;
                }
            }
            bool skip_unver = any_ver_nd && (non_drain_cnt > k_eff_chk);
            scored.reserve(skip_unver ? 64 : healthy.size());
            for (int pid : healthy) {
                if (skip_unver) {
                    auto pit = graph.path_stats.find(pid);
                    if (pit == graph.path_stats.end() || !pit->second.verified) continue;
                }
                const auto& pi = path_catalog.at(pid);
                scored.emplace(pid, graph.PredictPotential(pi, now_ms, profile, PriorD0(pi), bw_ref, has_diff));
            }
            working_set = Curate(healthy, draining, now_ms, scored, profile, bw_ref, has_diff);
            anchor_id = working_set.empty() ? -1 : working_set[0];
            last_curate_ms = now_ms;
        }

        int anc = working_set[0];
        std::vector<int> admitted = {anc};
        if (profile.name == "interactive") {
            auto it_a = graph.path_stats.find(anc);
            if (it_a != graph.path_stats.end() && it_a->second.verified &&
                (it_a->second.q_stand_ms > 15.0 || it_a->second.loss_ewma > 0.01)) {
                for (size_t i = 1; i < working_set.size(); ++i) {
                    int pid = working_set[i];
                    auto lit = graph.latent_pairs.find(PathPairKey(anc, pid));
                    if (lit != graph.latent_pairs.end() && now_ms < lit->second) continue;
                    if (PassesRwndGate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs)) {
                        admitted.push_back(pid);
                        break;
                    }
                }
            }
        } else {
            for (size_t i = 1; i < working_set.size(); ++i) {
                int pid = working_set[i];
                auto pit = graph.path_stats.find(pid);
                if (!is_cbr && rwnd_pkts > 0 && (pit == graph.path_stats.end() || !pit->second.verified)) {
                    if (pit == graph.path_stats.end() || (now_ms - pit->second.last_probe_ms) >= 500.0) {
                        auto& pe_n = graph.GetPath(pid, PriorD0(path_catalog.at(pid)));
                        pe_n.last_probe_ms = now_ms;
                        probes.push_back({pid, cfg.allow_peer_coop, 512});
                        graph.shadow_probes_sent += 1;
                    }
                    continue;
                }
                if (PassesRwndGate(pid, anc, is_cbr, rwnd_pkts, pkt_bytes, sfs)) {
                    admitted.push_back(pid);
                }
            }
        }

        double demand = cbr_demand_mbps;
        double floor_f = 0.003;
        if (!is_cbr) {
            double tot_bms = 0.0;
            for (int pid : admitted) {
                auto it = cc_state.find(pid);
                if (it != cc_state.end()) tot_bms += it->second.rate_b_ms;
            }
            demand = std::max(0.5, tot_bms * 8.0 / 1000.0);
            floor_f = 0.01;
        }
        SolveWaterfill(admitted, now_ms, demand, floor_f, profile, bw_ref, has_diff);

        uint32_t dst_as = path_catalog.at(anc).dst_as;
        MaybeProbe(healthy, draining, admitted, now_ms, scored, profile, dst_as,
                   sent_pkts * pkt_bytes, shadow_bytes_sent, bw_ref, has_diff, probes);
        StepLockIn(admitted, now_ms);
        return probes;
    }

    double GetPacingModFactor(int pid, double now_ms) const {
        if (!graph.has_active_lockin) return 1.0;
        const auto& ep = graph.active_lockin;
        if (now_ms < ep.start_ms || now_ms >= ep.end_ms) return 1.0;
        auto it = ep.codes.find(pid);
        if (it == ep.codes.end()) return 1.0;
        int idx = std::min(ep.L - 1, static_cast<int>((now_ms - ep.start_ms) / ep.chip_ms));
        return 1.0 + ep.eps * it->second[idx];
    }

    double GetCbrRateScale(double now_ms, bool is_cbr, bool has_deadline) {
        if (!is_cbr || weights.empty()) return 1.0;
        TrafficProfile profile = ResolveProfile(true, has_deadline, 0, 0, 1400);
        if (!profile.circuit_breaker) return 1.0;
        double w_sum = 0.0, l_sum = 0.0;
        for (const auto& kv : weights) {
            auto it = graph.path_stats.find(kv.first);
            if (it != graph.path_stats.end() && kv.second > 0.0) {
                w_sum += kv.second;
                l_sum += kv.second * std::max(it->second.loss_ewma, it->second.round_loss_ewma);
            }
        }
        if (w_sum <= 0.0) return cb_scale;
        double agg_loss = l_sum / w_sum;
        if (agg_loss > 0.05) {
            if (cb_overload_since_ms < 0.0) cb_overload_since_ms = now_ms;
            else if ((now_ms - cb_overload_since_ms) >= 500.0 && (now_ms - cb_last_step_ms) >= 500.0) {
                cb_scale = std::max(0.25, cb_scale * 0.80);
                cb_last_step_ms = now_ms;
            }
        } else {
            cb_overload_since_ms = -1.0;
            if (cb_scale < 1.0 && agg_loss < 0.01 && (now_ms - cb_last_step_ms) >= 1000.0) {
                cb_scale = std::min(1.0, cb_scale * 1.08);
                cb_last_step_ms = now_ms;
            }
        }
        return cb_scale;
    }

    int ChooseCleanReturnPath(int fwd_pid, double now_ms) {
        if (!cfg.allow_rx_ts || !cfg.allow_peer_coop) return fwd_pid;
        auto it = graph.path_stats.find(fwd_pid);
        if (it == graph.path_stats.end() || !it->second.verified) return fwd_pid;
        double min_r = it->second.min_rtt_win.HasVal() ? it->second.min_rtt_win.Value() : it->second.srtt_ms;
        double rev_th = std::max(10.0, 0.28 * min_r);
        auto rbit = graph.rev_bad_until.find(fwd_pid);
        bool in_hold = (rbit != graph.rev_bad_until.end() && now_ms < rbit->second);
        if (!in_hold) {
            // Hold expired cleanly: decay stale rev_q_ms once so original return path can be re-probed!
            if (rbit != graph.rev_bad_until.end()) {
                it->second.rev_q_ms *= 0.25;
                graph.rev_bad_until.erase(rbit);
            }
            if (it->second.rev_q_ms < rev_th) return fwd_pid;
            graph.rev_bad_until[fwd_pid] = now_ms + 15000.0;
        }
        uint32_t dst_as = path_catalog.at(fwd_pid).dst_as;
        int best_alt = fwd_pid;
        double best_sc = std::numeric_limits<double>::infinity();
        for (const auto& kv : graph.path_stats) {
            int p = kv.first;
            if (p == fwd_pid || !kv.second.verified) continue;
            auto cit = path_catalog.find(p);
            if (cit == path_catalog.end() || cit->second.dst_as != dst_as) continue;
            if (graph.IsPathQuarantined(cit->second, now_ms)) continue;
            double sc = kv.second.srtt_ms + 3.0 * kv.second.rev_q_ms;
            if (sc < best_sc || (sc == best_sc && p < best_alt)) { best_sc = sc; best_alt = p; }
        }
        return best_alt;
    }

    SubflowCcState& EnsureCcState(int pid, const SubflowRuntime& sf, uint32_t rwnd_pkts,
                                  const std::unordered_map<int, SubflowRuntime>& all_sfs) {
        auto it = cc_state.find(pid);
        if (it != cc_state.end()) return it->second;
        SubflowCcState ce;
        ce.Init(sf.min_rtt_ms, sf.pkt_bytes, cfg.l4s_capable);
        auto pit = graph.path_stats.find(pid);
        if (pit != graph.path_stats.end() && pit->second.verified && pit->second.bw_measured &&
            pit->second.q_stand_ms < std::max(3.5, 1.5 * pit->second.jitter_ms) && pit->second.loss_ewma < 0.005) {
            bool disj_ok = true;
            const auto& cand_ue = path_catalog.at(pid).undir_edges;
            for (const auto& kv : all_sfs) {
                if (kv.first == pid || kv.second.inflight <= 4) continue;
                const auto& o_ue = path_catalog.at(kv.first).undir_edges;
                if (HasIntersectionSorted(cand_ue, o_ue)) { disj_ok = false; break; }
            }
            if (disj_ok) {
                double min_r = pit->second.min_rtt_win.HasVal() ? pit->second.min_rtt_win.Value() : sf.min_rtt_ms;
                double bdp_p = (pit->second.bw_mbps * 125.0 * std::max(4.0, min_r)) / std::max<uint32_t>(sf.pkt_bytes, 1);
                double rw_lim = (rwnd_pkts > 0) ? (0.25 * rwnd_pkts) : 64.0;
                double iw = std::max(10.0, std::min({64.0, 0.35 * bdp_p, rw_lim}));
                ce.cwnd = iw;
                ce.w_max = iw;
                ce.rate_b_ms = std::max((2.0 * sf.pkt_bytes) / std::max(4.0, min_r), (iw * sf.pkt_bytes) / std::max(4.0, min_r));
            }
        }
        return cc_state.emplace(pid, std::move(ce)).first->second;
    }

    void OnAck(int pid,
               double now_ms,
               double rtt_ms,
               double rel_owd_ms,
               bool ecn_marked,
               uint32_t pkt_bytes,
               double pair_bw_mbps,
               double tx_time_ms,
               bool is_shadow,
               bool is_cbr,
               bool has_deadline,
               uint32_t rwnd_pkts,
               uint64_t sent_pkts,
               uint64_t rem_pkts,
               const SubflowRuntime& sf,
               const std::unordered_map<int, SubflowRuntime>& all_sfs,
               uint32_t acked_pkts = 1) {
        const auto& pi = path_catalog.at(pid);
        PathStats& pe = graph.Observe(pi, now_ms, false, rtt_ms, rel_owd_ms, ecn_marked, pkt_bytes,
                                      pair_bw_mbps, tx_time_ms, is_shadow, PriorD0(pi), acked_pkts);
        if (is_shadow) {
            double bw_ref = graph.ReferenceBwMbps(now_ms);
            bool has_diff = graph.HasBwDifferentiation(now_ms);
            bool in_ws = std::find(working_set.begin(), working_set.end(), pid) != working_set.end();
            if (in_ws || static_cast<int>(working_set.size()) < std::min(cfg.k_max, 2)) {
                last_curate_ms = -1e9;
            } else if (has_diff && cfg.allow_peer_coop && pair_bw_mbps > 0.0 && bw_ref > 0.01 &&
                       pair_bw_mbps >= 0.55 * bw_ref) {
                int hi_ws = 0;
                for (int wp : working_set) {
                    auto it = graph.path_stats.find(wp);
                    if (it != graph.path_stats.end() && it->second.bw_measured && it->second.bw_mbps >= 0.45 * bw_ref) ++hi_ws;
                }
                if (hi_ws < std::min(cfg.k_max, 2)) last_curate_ms = -1e9;
            }
            return;
        }
        if (is_cbr) return;

        auto& ce = EnsureCcState(pid, sf, rwnd_pkts, all_sfs);
        if (acked_pkts > 1) ce.bbr_round_acked += static_cast<int>(acked_pkts - 1);
        TrafficProfile profile = ResolveProfile(false, has_deadline, rem_pkts, sent_pkts, pkt_bytes);

        if (weights.size() >= 2 && (now_ms - graph.last_lockin_step_ms) >= 30.0 &&
            cfg.cc_engine != CcEngineType::MPQUIC_OLIA) {
            graph.last_lockin_step_ms = now_ms;
            std::vector<int> act;
            act.reserve(weights.size());
            for (const auto& kv : weights) act.push_back(kv.first);
            std::sort(act.begin(), act.end());
            StepLockIn(act, now_ms);
        }

        int n_c = NCoupled(pid, now_ms);
        double rw_cap = (rwnd_pkts > 0) ? static_cast<double>(rwnd_pkts) : static_cast<double>(sf.max_cwnd);
        bool ecn_now = pe.last_ack_ecn;

        if (profile.ledbat_slowdown) {
            ApplyLedbatAck(ce, sf, &pe, now_ms, pkt_bytes, n_c, rw_cap, profile);
            return;
        }

        switch (cfg.cc_engine) {
            case CcEngineType::P1_MPBBRv3Q:
                MPBBRv3QEngine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_now, n_c, rw_cap, profile, cfg.coex_profile, cfg.rk);
                break;
            case CcEngineType::P2_MPCopaSF:
            case CcEngineType::Copa_SP:
                MPCopaSFEngine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_now, n_c, rw_cap);
                break;
            case CcEngineType::Draft_BBRv3_SP:
                DraftBBRv3Engine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_now, rw_cap);
                break;
            case CcEngineType::V21_CoupledCubic:
                V21CoupledCubicEngine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_now, n_c, rw_cap);
                break;
            case CcEngineType::MPQUIC_OLIA:
            case CcEngineType::V3_ExtOliaAdapter: {
                std::vector<int> grp = {pid};
                std::unordered_map<int, double> rtts;
                for (const auto& kv : weights) {
                    int q = kv.first;
                    auto sit = all_sfs.find(q);
                    rtts[q] = (sit != all_sfs.end()) ? sit->second.srtt_ms : sf.srtt_ms;
                    if (q == pid) continue;
                    if (cfg.cc_engine == CcEngineType::MPQUIC_OLIA) {
                        grp.push_back(q);
                    } else {
                        auto lit = graph.latent_pairs.find(PathPairKey(pid, q));
                        if (lit != graph.latent_pairs.end() && now_ms < lit->second) grp.push_back(q);
                    }
                }
                std::sort(grp.begin(), grp.end());
                OliaEngine::OnAck(pid, ce, sf, grp, cc_state, rtts, now_ms, pkt_bytes, ecn_now, rw_cap);
                break;
            }
        }

        // C2 Real-Time Media SCReAMv2 smooth ref_wnd via dedicated media_cwnd_cap:
        // Uses profile.yield_target_ms (25ms, well inside 60ms E2E deadline) so BBRv1's ~10-20ms
        // AQM excursions do NOT trigger a downward spiral below media bitrate, and releases on ny_active!
        if (profile.media_smooth_alpha > 0.0) {
            if (now_ms < ce.bbr_ny_hold_until_ms) {
                ce.media_cwnd_cap = std::numeric_limits<double>::infinity();
            } else {
                double base_r = pe.min_rtt_win.HasVal() ? pe.min_rtt_win.Value() : sf.min_rtt_ms;
                double bw_m = pe.bw_measured ? std::max(0.5, pe.bw_mbps) : 10.0;
                double bdp_m = std::max(16.0, (bw_m * 125.0 * base_r) / std::max<uint32_t>(pkt_bytes, 1));
                double floor_m = std::max(20.0, 0.75 * bdp_m);
                double m_target = profile.yield_target_ms;  // 25.0 ms SCReAMv2 queue-delay ceiling
                bool q_rising_or_ecn = (pe.q_ewma_ms > pe.q_stand_ms + 2.0) || ecn_now;
                if (pe.q_stand_ms >= m_target && q_rising_or_ecn && (now_ms - ce.last_media_red_ms) >= std::max(10.0, sf.srtt_ms)) {
                    double fac = 1.0 - profile.media_smooth_alpha;
                    double cur_cap = std::min(ce.cwnd, ce.media_cwnd_cap);
                    ce.media_cwnd_cap = std::max(floor_m, cur_cap * fac);
                    ce.cwnd = std::min(ce.cwnd, ce.media_cwnd_cap);
                    ce.last_media_red_ms = now_ms;
                } else if (pe.q_stand_ms < m_target && std::isfinite(ce.media_cwnd_cap)) {
                    ce.media_cwnd_cap = std::min(rw_cap, ce.media_cwnd_cap + 1.0 / std::max(ce.media_cwnd_cap, 4.0));
                    if (ce.media_cwnd_cap >= 1.5 * bdp_m) ce.media_cwnd_cap = std::numeric_limits<double>::infinity();
                }
                if (std::isfinite(ce.media_cwnd_cap)) {
                    ce.cwnd = std::min(ce.cwnd, ce.media_cwnd_cap);
                    ce.rate_b_ms = std::min(ce.rate_b_ms,
                                            std::max((2.0 * pkt_bytes) / std::max(4.0, sf.srtt_ms),
                                                     (ce.media_cwnd_cap * pkt_bytes) / std::max(4.0, sf.srtt_ms)));
                }
            }
        }
    }

    void OnLoss(int pid,
                double now_ms,
                double tx_time_ms,
                uint32_t pkt_bytes,
                bool is_cbr,
                bool has_deadline,
                uint64_t sent_pkts,
                uint64_t rem_pkts) {
        const auto& pi = path_catalog.at(pid);
        PathStats& pe = graph.Observe(pi, now_ms, true, -1.0, std::numeric_limits<double>::quiet_NaN(),
                                      false, pkt_bytes, -1.0, tx_time_ms, false, PriorD0(pi));
        if (is_cbr) return;
        auto it = cc_state.find(pid);
        if (it == cc_state.end()) return;
        auto& ce = it->second;
        TrafficProfile profile = ResolveProfile(false, has_deadline, rem_pkts, sent_pkts, pkt_bytes);
        if (profile.ledbat_slowdown) {
            ApplyLedbatLoss(ce, &pe, now_ms, tx_time_ms, pkt_bytes);
            return;
        }
        int n_c = NCoupled(pid, now_ms);
        switch (cfg.cc_engine) {
            case CcEngineType::P1_MPBBRv3Q:
                MPBBRv3QEngine::OnLoss(ce, &pe, now_ms, tx_time_ms, pkt_bytes, n_c, cfg.coex_profile, cfg.rk);
                break;
            case CcEngineType::P2_MPCopaSF:
            case CcEngineType::Copa_SP:
                MPCopaSFEngine::OnLoss(ce, &pe, now_ms, tx_time_ms, pkt_bytes, n_c);
                break;
            case CcEngineType::Draft_BBRv3_SP:
                DraftBBRv3Engine::OnLoss(ce, tx_time_ms);
                break;
            case CcEngineType::V21_CoupledCubic:
                V21CoupledCubicEngine::OnLoss(ce, &pe, now_ms, tx_time_ms, pkt_bytes);
                break;
            case CcEngineType::MPQUIC_OLIA:
            case CcEngineType::V3_ExtOliaAdapter:
                OliaEngine::OnLoss(ce, pe.srtt_ms, now_ms, tx_time_ms, pkt_bytes);
                break;
        }
    }

    // Zero-trust SCMP-off handler: forged SCMP is strictly ignored when cfg.enable_scmp == false!
    void OnScmpInterfaceDown(const ScionEdge& ue, double now_ms) {
        if (!cfg.enable_scmp) return;  // Zero-trust default!
        graph.QuarantineEdge(ue, now_ms);
        last_curate_ms = -1e9;
    }

    bool OnPathSilence(int pid, double now_ms, uint32_t pkt_bytes) {
        if (n_cands <= 1) {
            auto it = cc_state.find(pid);
            if (it != cc_state.end()) {
                it->second.cwnd = std::max(4.0, 0.5 * it->second.cwnd);
                it->second.ssthresh = it->second.cwnd;
                double rtt = 40.0;
                auto pit = graph.path_stats.find(pid);
                if (pit != graph.path_stats.end()) rtt = std::max(4.0, pit->second.srtt_ms);
                it->second.rate_b_ms = std::max((2.0 * pkt_bytes) / rtt, (it->second.cwnd * pkt_bytes) / rtt);
            }
            return false;
        }
        const auto& pi = path_catalog.at(pid);
        std::vector<ScionEdge> suspects;
        // Sibling-ACK-aware exclusion: exclude any edge actively ACKed by a live sibling path within 50 ms
        // so sub-250ms silent-cut failovers never collaterally quarantine a live shared access/bridge edge.
        for (const auto& de : pi.dir_edges) {
            if ((now_ms - graph.GetEdge(de).last_acked_ms) >= 50.0) {
                suspects.push_back(UndirectedEdge(de));
            }
        }
        const auto& to_q = suspects.empty() ? pi.undir_edges : suspects;
        for (const auto& ue : to_q) graph.QuarantineEdge(ue, now_ms);
        last_curate_ms = -1e9;
        return true;
    }

    void OnShadowProbeTimeout(int pid) {
        auto& pe = graph.GetPath(pid, PriorD0(path_catalog.at(pid)));
        pe.failed_probes += 1;
    }

    int NCoupled(int pid, double now_ms) const {
        if (cfg.cc_engine == CcEngineType::MPQUIC_OLIA) {
            return std::max<int>(1, static_cast<int>(weights.size()));
        }
        int n = 1;
        for (const auto& kv : weights) {
            int q = kv.first;
            if (q == pid) continue;
            auto lit = graph.latent_pairs.find(PathPairKey(pid, q));
            if (lit != graph.latent_pairs.end() && now_ms < lit->second) ++n;
        }
        return n;
    }

    size_t EstimateMemoryBytes() const {
        size_t sz = sizeof(*this) + graph.EstimateMemoryBytes();
        sz += path_catalog.size() * (sizeof(int) + sizeof(ScionPathInfo) + 128);
        sz += cc_state.size() * (sizeof(int) + sizeof(SubflowCcState) + 32);
        sz += (all_candidate_ids.capacity() + stratified_ids.capacity() + working_set.capacity()) * sizeof(int);
        sz += (weights.size() + rates.size()) * (sizeof(int) + sizeof(double) + 32);
        sz += (cached_all_edges.size() + cached_e_bridge.size() + e_bridge.size()) * (sizeof(ScionEdge) + 48);
        return sz;
    }

  private:
    static bool HasIntersectionSorted(const std::vector<ScionEdge>& a, const std::vector<ScionEdge>& b) {
        size_t i = 0, j = 0;
        while (i < a.size() && j < b.size()) {
            if (a[i] == b[j]) return true;
            if (a[i] < b[j]) ++i;
            else ++j;
        }
        return false;
    }

    const std::vector<int>& GetStratified() {
        if (stratified_valid) return stratified_ids;
        stratified_ids.clear();
        if (static_cast<int>(all_candidate_ids.size()) <= cfg.candidate_cap) {
            stratified_ids = all_candidate_ids;
            stratified_valid = true;
            return stratified_ids;
        }
        // Stratify strictly by visible (ingress_edge, egress_edge) & visible inter-AS hop count
        std::map<ScionEdge, std::map<ScionEdge, std::vector<int>>> by_in;
        for (int pid : all_candidate_ids) {
            const auto& de = path_catalog.at(pid).dir_edges;
            ScionEdge ein = de.empty() ? ScionEdge{} : de.front();
            ScionEdge eout = de.empty() ? ScionEdge{} : de.back();
            by_in[ein][eout].push_back(pid);
        }
        std::vector<std::vector<int>> in_streams;
        for (auto& kv_in : by_in) {
            std::vector<std::vector<int>> out_b;
            for (auto& kv_out : kv_in.second) {
                auto& v = kv_out.second;
                std::sort(v.begin(), v.end(), [&](int a, int b) {
                    size_t sa = path_catalog.at(a).dir_edges.size();
                    size_t sb = path_catalog.at(b).dir_edges.size();
                    return (sa != sb) ? (sa < sb) : (a < b);
                });
                out_b.push_back(std::move(v));
            }
            std::vector<int> st;
            size_t idx = 0;
            while (true) {
                bool added = false;
                for (const auto& b : out_b) {
                    if (idx < b.size()) { st.push_back(b[idx]); added = true; }
                }
                if (!added) break;
                ++idx;
            }
            in_streams.push_back(std::move(st));
        }
        size_t idx = 0;
        while (static_cast<int>(stratified_ids.size()) < cfg.candidate_cap) {
            bool added = false;
            for (const auto& st : in_streams) {
                if (idx < st.size()) {
                    stratified_ids.push_back(st[idx]);
                    added = true;
                    if (static_cast<int>(stratified_ids.size()) >= cfg.candidate_cap) break;
                }
            }
            if (!added) break;
            ++idx;
        }
        stratified_valid = true;
        return stratified_ids;
    }

    bool PassesRwndGate(int pb, int anc, bool is_cbr, uint32_t rwnd_pkts, uint32_t pkt_b,
                        const std::unordered_map<int, SubflowRuntime>& sfs) const {
        if (!cfg.rk.enable_wrx_gate || is_cbr || rwnd_pkts == 0) return true;
        auto it_b = graph.path_stats.find(pb);
        if (it_b == graph.path_stats.end() || !it_b->second.verified) return false;
        auto it_a = graph.path_stats.find(anc);
        auto sfa_it = sfs.find(anc);
        auto cea_it = cc_state.find(anc);

        double tau_a = (it_a != graph.path_stats.end() && it_a->second.min_rtt_win.HasVal())
                           ? it_a->second.min_rtt_win.Value()
                           : (2.0 * PriorD0(path_catalog.at(anc)));
        double tau_b = it_b->second.min_rtt_win.HasVal()
                           ? it_b->second.min_rtt_win.Value()
                           : (2.0 * PriorD0(path_catalog.at(pb)));
        double bw_a = 0.0;
        if (it_a != graph.path_stats.end() && it_a->second.bw_measured) bw_a = std::max(bw_a, it_a->second.bw_mbps);
        if (sfa_it != sfs.end() && sfa_it->second.total_acked >= 8) {
            bw_a = std::max(bw_a, sfa_it->second.delivery_rate_b_ms * 8.0 / 1000.0);
        }
        double r_a_pkts_ms = 10.0 / std::max(4.0, tau_a);
        if (bw_a > 0.01) r_a_pkts_ms = (bw_a * 125.0) / std::max<uint32_t>(pkt_b, 1);
        else if (cea_it != cc_state.end()) r_a_pkts_ms = std::max(0.05, cea_it->second.cwnd / std::max(4.0, tau_a));

        if (tau_b > tau_a + 15.0) {
            return (r_a_pkts_ms * tau_b) <= 0.80 * static_cast<double>(rwnd_pkts);
        }
        bool anc_uncong = (it_a == graph.path_stats.end()) || (it_a->second.q_stand_ms < 15.0 && it_a->second.loss_ewma < 0.015);
        bool anc_sat = (cea_it != cc_state.end() && cea_it->second.cwnd >= 0.70 * rwnd_pkts);
        if (bw_a > 0.01 && (r_a_pkts_ms * tau_a) > 1.20 * rwnd_pkts && (anc_uncong || anc_sat)) {
            double bw_b = it_b->second.bw_measured ? it_b->second.bw_mbps : 0.0;
            if (!(tau_b < 0.85 * tau_a && bw_b >= 0.70 * bw_a)) return false;
        }
        return true;
    }

    std::vector<int> Curate(const std::vector<int>& healthy,
                            const std::unordered_set<int>& draining,
                            double now_ms,
                            const std::unordered_map<int, ScaleFreeInterfaceGraph::PotentialResult>& scored,
                            const TrafficProfile& profile,
                            double bw_ref,
                            bool has_diff) {
        int k_eff = std::min(cfg.k_max, profile.max_k_cap);
        std::vector<int> pool;
        for (int p : healthy) if (!draining.count(p)) pool.push_back(p);
        if (pool.empty()) pool = healthy;
        auto safe_pot = [&](int p) -> double {
            auto sit = scored.find(p);
            if (sit != scored.end()) return sit->second.pot;
            const auto& pi = path_catalog.at(p);
            return graph.PredictPotential(pi, now_ms, profile, PriorD0(pi), bw_ref, has_diff).pot;
        };
        auto safe_lcb = [&](int p) -> double {
            auto sit = scored.find(p);
            if (sit != scored.end()) return sit->second.lcb;
            const auto& pi = path_catalog.at(p);
            return graph.PredictPotential(pi, now_ms, profile, PriorD0(pi), bw_ref, has_diff).lcb;
        };
        // Compute universal bridge edges before early return so N <= K_max paths never flag access bridges as sbl_edges!
        if (healthy.size() == all_candidate_ids.size()) {
            e_bridge = cached_e_bridge;
        } else {
            e_bridge.clear();
            const auto& u0 = path_catalog.at(healthy[0]).undir_edges;
            e_bridge.insert(u0.begin(), u0.end());
            for (size_t i = 1; i < healthy.size() && !e_bridge.empty(); ++i) {
                std::set<ScionEdge> nxt;
                for (const auto& ue : path_catalog.at(healthy[i]).undir_edges) {
                    if (e_bridge.count(ue)) nxt.insert(ue);
                }
                e_bridge = std::move(nxt);
            }
        }
        if (static_cast<int>(pool.size()) <= k_eff) {
            std::sort(pool.begin(), pool.end(), [&](int a, int b) {
                double pa = safe_pot(a), pb = safe_pot(b);
                return (pa != pb) ? (pa < pb) : (a < b);
            });
            return pool;
        }

        std::unordered_set<int> prev_ws(working_set.begin(), working_set.end());
        std::vector<int> verified;
        for (int p : pool) {
            auto it = graph.path_stats.find(p);
            if (it != graph.path_stats.end() && it->second.verified) verified.push_back(p);
        }
        const auto& score_pool = verified.empty() ? pool : verified;
        double best_pot = 1e18;
        for (int p : score_pool) {
            auto sit = scored.find(p);
            if (sit != scored.end()) best_pot = std::min(best_pot, sit->second.pot);
        }
        if (best_pot > 1e17) best_pot = 25.0;
        double hyst = std::max(18.0, 0.45 * best_pot);

        auto eff_pot = [&](int p) -> double {
            auto sit = scored.find(p);
            double pot = (sit != scored.end()) ? sit->second.pot : 1e6;
            if (prev_ws.count(p)) {
                auto it = graph.path_stats.find(p);
                if (it != graph.path_stats.end() && it->second.loss_ewma < 0.06 &&
                    graph.SblFraction(path_catalog.at(p), now_ms) == 0.0) {
                    bool cap_ok = (!has_diff) || (it->second.bw_measured && it->second.bw_mbps >= 0.45 * bw_ref);
                    if (cap_ok) {
                        double q_disc = 3.0 * std::min(20.0, it->second.q_ewma_ms);
                        return std::max(1.0, pot - q_disc - hyst);
                    }
                }
            }
            return pot;
        };

        std::vector<int> cand_m;
        if (!verified.empty()) {
            std::sort(verified.begin(), verified.end(), [&](int a, int b) {
                double pa = eff_pot(a), pb = eff_pot(b);
                return (pa != pb) ? (pa < pb) : (a < b);
            });
            if (has_diff && bw_ref > 0.01 && profile.w_delay < 2.8) {
                std::vector<int> hi_v, lo_v;
                for (int p : verified) {
                    const auto& ps = graph.path_stats.at(p);
                    if (ps.bw_measured && ps.bw_mbps >= 0.45 * bw_ref) hi_v.push_back(p);
                    else lo_v.push_back(p);
                }
                for (int p : hi_v) if (cand_m.size() < 16) cand_m.push_back(p);
                for (int p : lo_v) if (cand_m.size() < 16) cand_m.push_back(p);
            } else {
                for (int p : verified) if (cand_m.size() < 16) cand_m.push_back(p);
            }
        } else {
            auto tmp = pool;
            std::sort(tmp.begin(), tmp.end(), [&](int a, int b) {
                double pa = safe_lcb(a), pb = safe_lcb(b);
                return (pa != pb) ? (pa < pb) : (a < b);
            });
            for (int p : tmp) if (cand_m.size() < 16) cand_m.push_back(p);
        }

        int anc = cand_m[0];
        if (anchor_id >= 0 && anchor_id != anc && std::find(cand_m.begin(), cand_m.end(), anchor_id) != cand_m.end()) {
            auto ito = graph.path_stats.find(anchor_id);
            auto itn = graph.path_stats.find(anc);
            if (ito != graph.path_stats.end() && ito->second.loss_ewma < 0.06 &&
                graph.SblFraction(path_catalog.at(anchor_id), now_ms) == 0.0) {
                if (eff_pot(anchor_id) <= eff_pot(anc) + std::max(12.0, 0.15 * best_pot)) {
                    bool new_much_faster = (itn != graph.path_stats.end() && itn->second.bw_measured &&
                                            ito->second.bw_measured && itn->second.bw_mbps >= 1.8 * ito->second.bw_mbps);
                    if (!new_much_faster) anc = anchor_id;
                }
            }
        }

        // Hypergraph Log-Det features (e_bridge already computed above for all pool sizes)
        double min_ep = 1e18;
        std::unordered_map<int, double> ep_map;
        for (int p : cand_m) {
            double v = eff_pot(p);
            ep_map[p] = v;
            min_ep = std::min(min_ep, v);
        }
        min_ep = std::max(1.0, min_ep);

        struct FeatVec {
            std::map<std::pair<int, uint64_t>, double> entries;
        };
        std::unordered_map<int, FeatVec> feats;
        for (int p : cand_m) {
            const auto& pi = path_catalog.at(p);
            double rel_d = std::max(0.0, (ep_map[p] - min_ep) / min_ep);
            double phi = 1.0 / (1.0 + 1.2 * rel_d + 4.0 * graph.SblFraction(pi, now_ms));
            FeatVec fv;
            double sq = 0.0;
            for (const auto& ue : pi.undir_edges) {
                if (e_bridge.count(ue)) continue;
                uint64_t h = EdgeKey64(ue);
                fv.entries[{0, h}] = 1.0;
                sq += 1.0;
            }
            for (uint32_t a : pi.ases) {
                fv.entries[{1, a}] = 0.5;
                sq += 0.25;
            }
            fv.entries[{2, static_cast<uint64_t>(p)}] = 0.25;
            sq += 0.0625;
            double nrm = std::max(1e-9, std::sqrt(sq));
            for (auto& kv : fv.entries) kv.second = phi * kv.second / nrm;
            feats.emplace(p, std::move(fv));
        }

        auto dot = [&](int pa, int pb) -> double {
            const auto& fa = feats.at(pa).entries;
            const auto& fb = feats.at(pb).entries;
            double s = 0.0;
            for (const auto& kv : fa) {
                auto it = fb.find(kv.first);
                if (it != fb.end()) s += kv.second * it->second;
            }
            return s;
        };

        auto logdet = [&](const std::vector<int>& sub) -> double {
            int m = static_cast<int>(sub.size());
            std::vector<std::vector<double>> G(m, std::vector<double>(m, 0.0));
            for (int i = 0; i < m; ++i) {
                for (int j = i; j < m; ++j) {
                    double v = dot(sub[i], sub[j]) + (i == j ? 0.15 : 0.0);
                    G[i][j] = G[j][i] = v;
                }
            }
            return CholeskyLogDet(G);
        };

        auto is_hi = [&](int p) -> bool {
            auto it = graph.path_stats.find(p);
            return has_diff && it != graph.path_stats.end() && it->second.bw_measured && it->second.bw_mbps >= 0.45 * bw_ref;
        };

        std::vector<int> selected = {anc};
        std::set<ScionEdge> used_nonb;
        for (const auto& ue : path_catalog.at(anc).undir_edges) {
            if (!e_bridge.count(ue)) used_nonb.insert(ue);
        }
        int hi_count = is_hi(anc) ? 1 : 0;

        while (static_cast<int>(selected.size()) < k_eff) {
            std::vector<int> rem;
            for (int p : cand_m) {
                if (std::find(selected.begin(), selected.end(), p) == selected.end()) rem.push_back(p);
            }
            if (rem.empty()) break;
            if (has_diff && hi_count >= 2) {
                // First prefer additional high-BW disjoint paths; if none remain, still admit
                // completely edge-disjoint secondary corridors contributing >= 25% of bw_ref
                // (prevents non-monotonic capacity regression on N=5 while keeping narrow 8M/50M=16% DAG paths out!)
                std::vector<int> hi_rem, sec_rem;
                for (int p : rem) {
                    if (is_hi(p)) {
                        hi_rem.push_back(p);
                    } else {
                        auto it = graph.path_stats.find(p);
                        if (it != graph.path_stats.end() && it->second.bw_measured &&
                            it->second.bw_mbps >= 0.25 * bw_ref) {
                            sec_rem.push_back(p);
                        }
                    }
                }
                rem = !hi_rem.empty() ? std::move(hi_rem) : std::move(sec_rem);
                if (rem.empty()) break;
            } else if (has_diff && hi_count >= 1) {
                std::vector<int> hi_r;
                for (int p : rem) if (is_hi(p)) hi_r.push_back(p);
                if (!hi_r.empty()) rem = std::move(hi_r);
            }

            std::vector<int> eval_cands;
            if (has_diff && hi_count >= 2) {
                for (int p : rem) {
                    bool ov = false;
                    for (const auto& ue : path_catalog.at(p).undir_edges) {
                        if (!e_bridge.count(ue) && used_nonb.count(ue)) { ov = true; break; }
                    }
                    if (!ov) eval_cands.push_back(p);
                }
                if (eval_cands.empty()) break;
            } else {
                eval_cands = rem;
            }

            double base_ld = logdet(selected);
            int best_p = -1;
            double best_gain = -1e18;
            for (int p : eval_cands) {
                auto trial = selected;
                trial.push_back(p);
                double g = logdet(trial) - base_ld;
                if (g > best_gain) { best_gain = g; best_p = p; }
            }
            if (best_p < 0) break;
            selected.push_back(best_p);
            for (const auto& ue : path_catalog.at(best_p).undir_edges) {
                if (!e_bridge.count(ue)) used_nonb.insert(ue);
            }
            if (is_hi(best_p)) hi_count += 1;
        }
        return selected;
    }

    void MaybeProbe(const std::vector<int>& healthy,
                    const std::unordered_set<int>& draining,
                    const std::vector<int>& active,
                    double now_ms,
                    const std::unordered_map<int, ScaleFreeInterfaceGraph::PotentialResult>& scored,
                    const TrafficProfile& profile,
                    uint32_t dst_as,
                    uint64_t data_bytes_sent,
                    uint64_t shadow_bytes_sent,
                    double bw_ref,
                    bool bw_diff,
                    std::vector<ProbeOrder>& out_probes) {
        if (healthy.size() <= 1 || (now_ms - graph.last_shadow_probe_ms) < 60.0) return;
        std::unordered_set<int> act_set(active.begin(), active.end());
        std::vector<int> explore;
        explore.reserve(healthy.size());
        for (int p : healthy) if (!draining.count(p) && !act_set.count(p)) explore.push_back(p);
        if (explore.empty()) return;

        double hi_thresh = (bw_ref > 0.01 && bw_diff) ? (0.55 * bw_ref) : 0.0;
        double elim_thresh = (bw_ref > 0.01 && bw_diff) ? (0.40 * bw_ref) : 0.0;
        int dst_sent = graph.dst_shadow_probes_sent[dst_as];

        std::unordered_set<ScionEdge, ScionEdgeHash> unseen_edges;
        for (const auto& e : cached_all_edges) {
            auto it = graph.edge_beliefs.find(e);
            if (it == graph.edge_beliefs.end() || (it->second.probe_cnt == 0 && it->second.obs < 0.5)) {
                unseen_edges.insert(e);
            }
        }
        double unseen_frac = static_cast<double>(unseen_edges.size()) / std::max<size_t>(1, cached_all_edges.size());

        std::set<ScionEdge> hi_edges;
        int hi_disj = 0;
        if (hi_thresh > 0.0) {
            for (int ap : active) {
                auto it = graph.path_stats.find(ap);
                if (it != graph.path_stats.end() && it->second.bw_measured && it->second.bw_mbps >= hi_thresh) {
                    bool ov = false;
                    for (const auto& ue : path_catalog.at(ap).undir_edges) {
                        if (!e_bridge.count(ue) && hi_edges.count(ue)) { ov = true; break; }
                    }
                    if (!ov) {
                        hi_disj += 1;
                        for (const auto& ue : path_catalog.at(ap).undir_edges) {
                            if (!e_bridge.count(ue)) hi_edges.insert(ue);
                        }
                    }
                }
            }
        }

        int edge_cap = std::min<int>(96, std::max<int>(28, static_cast<int>(cached_all_edges.size())));
        bool any_unseen_small = (explore.size() <= 4) && std::any_of(explore.begin(), explore.end(), [&](int p) {
            return graph.path_stats.find(p) == graph.path_stats.end();
        });
        bool need_more = (!bw_diff && explore.size() >= 6 && dst_sent < edge_cap) ||
                         (unseen_frac > 0.10 && dst_sent < std::max(24, edge_cap)) ||
                         (bw_diff && hi_disj < std::min({cfg.k_max, profile.max_k_cap, 2})) ||
                         any_unseen_small;
        double interval = (need_more && dst_sent < 96) ? 60.0 : 250.0;
        if ((now_ms - graph.last_shadow_probe_ms) < interval) return;

        // Early exit when all gems already active & no more probing needed (unlocks O(K) fast path!)
        if (hi_thresh > 0.0 && !need_more && hi_disj >= std::min({cfg.k_max, profile.max_k_cap, 2})) {
            graph.last_shadow_probe_ms = now_ms;
            graph.next_probe_allowed_ms = now_ms + 1200.0;
            return;
        }
        if (dst_sent >= 96 && !need_more) {
            graph.last_shadow_probe_ms = now_ms;
            graph.next_probe_allowed_ms = now_ms + 1200.0;
            return;
        }
        graph.next_probe_allowed_ms = now_ms + interval;

        bool use_pair = cfg.allow_peer_coop && (profile.name == "bulk" || profile.name == "scavenger" || profile.name == "constant_rate") && (healthy.size() > 2);
        uint32_t pair_sz = 512;
        uint64_t bytes_each = use_pair ? (2ULL * pair_sz) : 64ULL;
        double budget_frac = (healthy.size() <= 5) ? 0.005 : 0.012;
        int cold_cap = std::min<int>(static_cast<int>(explore.size()) * 2, std::max<int>(56, std::min<int>(96, static_cast<int>(cached_all_edges.size()))));
        if (dst_sent >= cold_cap) {
            uint64_t db = std::max<uint64_t>(1, data_bytes_sent);
            if (static_cast<double>(shadow_bytes_sent + bytes_each) > budget_frac * db) {
                use_pair = false;
                bytes_each = 64;
                if (static_cast<double>(shadow_bytes_sent + bytes_each) > budget_frac * db) return;
            }
        }

        std::unordered_set<ScionEdge, ScionEdgeHash> e_hi, e_nar;
        if (cfg.rk.enable_unit_prop_edge) {
            if (hi_thresh > 0.0) {
                for (const auto& kv : graph.edge_beliefs) {
                    if ((now_ms - kv.second.bw_lower_ts) < 10000.0 && kv.second.bw_lower >= hi_thresh) e_hi.insert(kv.first);
                }
            }
            if (elim_thresh > 0.0) {
                for (const auto& kv : graph.edge_upper_bw) {
                    if ((now_ms - kv.second.second) < 10000.0 && kv.second.first < elim_thresh) e_nar.insert(kv.first);
                }
            }
        }

        int burst = (need_more && explore.size() >= 6 && dst_sent < 85) ? 5 : 1;
        // Pre-filter explore candidates ONCE before the burst loop (cuts N=500 discovery CPU by ~5x!)
        struct ExploreCand {
            int pid;
            bool is_disj;
            double cached_lcb;
            double cached_pot;
            const PathStats* ps;
        };
        std::vector<ExploreCand> elig;
        elig.reserve(explore.size());
        for (int p : explore) {
            auto pit = graph.path_stats.find(p);
            if (pit != graph.path_stats.end() && (now_ms - pit->second.last_probe_ms) < 2000.0) continue;
            const auto& pi = path_catalog.at(p);
            if (pi.dir_edges.empty()) continue;
            bool has_nar = false;
            if (!e_nar.empty()) {
                for (const auto& de : pi.dir_edges) if (e_nar.count(de)) { has_nar = true; break; }
            }
            if (has_nar) continue;
            bool any_nonb = false, ov_hi = false;
            for (const auto& ue : pi.undir_edges) {
                if (e_bridge.count(ue)) continue;
                any_nonb = true;
                if (hi_edges.count(ue)) { ov_hi = true; break; }
            }
            double lcb_v = 25.0, pot_v = 25.0;
            auto sit = scored.find(p);
            if (sit != scored.end()) {
                lcb_v = sit->second.lcb;
                pot_v = sit->second.pot;
            } else if (pit != graph.path_stats.end()) {
                double est_d = pit->second.d0_ms + pit->second.q_ewma_ms;
                lcb_v = est_d;
                pot_v = est_d;
            } else {
                double pd0 = PriorD0(pi);
                lcb_v = pd0;
                pot_v = pd0;
            }
            elig.push_back({p, any_nonb && !ov_hi, lcb_v, pot_v, (pit != graph.path_stats.end()) ? &pit->second : nullptr});
        }

        std::unordered_set<ScionEdge, ScionEdgeHash> tested_tick;
        std::vector<ScionEdge> unk, fresh;
        unk.reserve(8);
        fresh.reserve(8);
        int sent = 0;
        for (int b = 0; b < burst; ++b) {
            int best_p = -1;
            double best_sc = -1e18;
            for (const auto& ec : elig) {
                int p = ec.pid;
                if (ec.ps && (now_ms - ec.ps->last_probe_ms) < 2000.0) continue;
                const auto& pi = path_catalog.at(p);
                bool is_disj = ec.is_disj;

                unk.clear();
                fresh.clear();
                for (const auto& de : pi.dir_edges) {
                    if (!e_hi.count(de)) {
                        unk.push_back(de);
                        if (!tested_tick.count(de)) {
                            auto ebit = graph.edge_beliefs.find(de);
                            if (ebit == graph.edge_beliefs.end() || (now_ms - ebit->second.last_probe_ms) >= 250.0) {
                                fresh.push_back(de);
                            }
                        }
                    }
                }

                double sc = -1e18;
                if (!cfg.rk.enable_unit_prop_edge) {
                    // Ablation mode (-UnitPropEdgeGraph): path-level uniform exploration without edge-factorization
                    double unver_b = (!ec.ps || !ec.ps->verified) ? 100.0 : 0.0;
                    sc = unver_b + graph.rng.Uniform(0.0, 10.0);
                } else if (!e_hi.empty()) {
                    if (unk.empty() && is_disj) {
                        double unver = (!ec.ps || !ec.ps->bw_measured) ? 900.0 : 100.0;
                        sc = 25000.0 + unver - 0.2 * ec.cached_pot;
                    } else if (!unk.empty() && need_more && !fresh.empty()) {
                        int disj_unk = 0;
                        for (const auto& e : fresh) if (!hi_edges.count(UndirectedEdge(e))) ++disj_unk;
                        if (disj_unk == 0) continue;
                        int disj_ends = 0;
                        for (const auto& end_e : {pi.dir_edges.front(), pi.dir_edges.back()}) {
                            bool in_f = std::find(fresh.begin(), fresh.end(), end_e) != fresh.end();
                            auto ebit = graph.edge_beliefs.find(end_e);
                            if (in_f && !hi_edges.count(UndirectedEdge(end_e)) &&
                                (ebit == graph.edge_beliefs.end() || ebit->second.probe_cnt == 0)) {
                                ++disj_ends;
                            }
                        }
                        double nar_risk = 0.0;
                        for (const auto& e : unk) {
                            auto nit = graph.edge_narrow_prob.find(e);
                            if (nit != graph.edge_narrow_prob.end()) nar_risk += nit->second;
                        }
                        double sum_pc = 0.0;
                        for (const auto& e : fresh) {
                            auto ebit = graph.edge_beliefs.find(e);
                            if (ebit != graph.edge_beliefs.end()) sum_pc += ebit->second.probe_cnt;
                        }
                        double avg_pc = sum_pc / fresh.size();
                        sc = 3000.0 / (unk.size() + 0.35) + 450.0 * disj_unk + 600.0 * disj_ends -
                             700.0 * nar_risk - 240.0 * avg_pc + (is_disj ? 700.0 : 0.0);
                    } else {
                        continue;
                    }
                } else {
                    int unseen_now = 0;
                    double edge_nov = 0.0;
                    for (const auto& de : pi.dir_edges) {
                        if (unseen_edges.count(de) && !tested_tick.count(de)) ++unseen_now;
                        auto ebit = graph.edge_beliefs.find(de);
                        int pc = (ebit != graph.edge_beliefs.end()) ? ebit->second.probe_cnt : 0;
                        edge_nov += 30.0 / (pc + 1.0);
                    }
                    auto iok = std::make_pair(pi.dir_edges.front(), pi.dir_edges.back());
                    int io_cnt = graph.io_probe_cnt.count(iok) ? graph.io_probe_cnt[iok] : 0;
                    double unver_b = (!ec.ps || !ec.ps->verified) ? 60.0 : 0.0;
                    sc = 220.0 * unseen_now + edge_nov + unver_b - 90.0 * io_cnt +
                         (is_disj ? 60.0 : 0.0) - 0.10 * ec.cached_lcb;
                }
                if (sc > best_sc) { best_sc = sc; best_p = p; }
            }
            if (best_p < 0) break;
            auto& pe = graph.GetPath(best_p, PriorD0(path_catalog.at(best_p)));
            pe.last_probe_ms = now_ms;
            for (auto& ec : elig) if (ec.pid == best_p) { ec.ps = &pe; break; }
            out_probes.push_back({best_p, use_pair, pair_sz});
            graph.shadow_probes_sent += 1;
            graph.dst_shadow_probes_sent[dst_as] += 1;
            const auto& des = path_catalog.at(best_p).dir_edges;
            if (!des.empty()) graph.io_probe_cnt[{des.front(), des.back()}] += 1;
            for (const auto& e : des) {
                auto& ee = graph.GetEdge(e);
                ee.last_probe_ms = now_ms;
                ee.probe_cnt += 1;
                unseen_edges.erase(e);
                if (!e_hi.count(e)) tested_tick.insert(e);
            }
            ++sent;
        }
        if (sent == 0) {
            graph.next_probe_allowed_ms = now_ms + 1200.0;
        }
        if (sent > 0) graph.last_shadow_probe_ms = now_ms;
    }

    void SolveWaterfill(const std::vector<int>& active,
                        double now_ms,
                        double demand_mbps,
                        double floor_frac,
                        const TrafficProfile& profile,
                        double bw_ref,
                        bool has_diff) {
        size_t k = active.size();
        if (k == 0) { weights.clear(); return; }
        if (k == 1) {
            weights.clear();
            weights[active[0]] = 1.0;
            rates.clear();
            rates[active[0]] = demand_mbps;
            return;
        }
        std::unordered_map<int, double> pots, d0s;
        double min_pot = 1e18, min_d0 = 1e18, srtt_max = 10.0;
        for (int p : active) {
            const auto& pi = path_catalog.at(p);
            double pot = graph.PredictPotential(pi, now_ms, profile, PriorD0(pi), bw_ref, has_diff).pot;
            auto pit = graph.path_stats.find(p);
            double c_hat = (pit != graph.path_stats.end() && pit->second.bw_measured)
                               ? std::max(0.05, pit->second.bw_mbps)
                               : std::max(1.0, demand_mbps / k);
            double prev_r = rates.count(p) ? rates[p] : (demand_mbps / k);
            double util = prev_r / c_hat;
            double cbr_barrier = 0.0;
            if (profile.name == "constant_rate" && pit != graph.path_stats.end() && pit->second.bw_measured &&
                (pit->second.pair_bw_mbps > 0.0 || pit->second.q_ewma_ms > 0.4) && util > 0.78) {
                // Smooth convex headroom barrier above 78% utilization for CBR datagrams
                // (gated on packet-pair or queue observation so app-limited deliv_est cannot self-oscillate!)
                double exc = util - 0.78;
                cbr_barrier = 80.0 * (exc * exc) / 0.04;
            }
            pots[p] = pot + prev_r / c_hat + cbr_barrier;
            double d0 = (pit != graph.path_stats.end()) ? pit->second.d0_ms : PriorD0(pi);
            d0s[p] = d0;
            min_pot = std::min(min_pot, pots[p]);
            min_d0 = std::min(min_d0, d0);
            srtt_max = std::max(srtt_max, (pit != graph.path_stats.end()) ? pit->second.srtt_ms : (2.0 * d0));
        }

        std::unordered_map<int, double> x_old;
        double s_old = 0.0;
        for (int p : active) {
            double v = weights.count(p) ? weights[p] : (1.0 / k);
            x_old[p] = v;
            s_old += v;
        }
        if (s_old <= 0.0) s_old = 1.0;
        for (int p : active) x_old[p] /= s_old;

        double dt_ms = (last_wf_ms > -1e8) ? std::max(10.0, now_ms - last_wf_ms) : 200.0;
        double eta = cfg.kappa * std::min(1.0, dt_ms / std::max(srtt_max, 10.0));
        double d_sc = std::max(15.0, min_d0);

        std::unordered_map<int, double> y;
        double sy = 0.0;
        for (int p : active) {
            double arg = std::max(-4.0, std::min(4.0, eta * (pots[p] - min_pot) / d_sc));
            double v = x_old[p] * std::exp(-arg);
            y[p] = v;
            sy += v;
        }
        if (sy <= 0.0) sy = 1.0;
        double tv = 0.0;
        for (int p : active) {
            y[p] /= sy;
            tv += 0.5 * std::abs(y[p] - x_old[p]);
        }
        double gam = (tv > 1e-12) ? std::min(1.0, cfg.b_slew / tv) : 1.0;
        double rem = std::max(0.0, 1.0 - static_cast<double>(k) * floor_frac);
        std::unordered_map<int, double> x;
        double sx = 0.0;
        for (int p : active) {
            double v = rem * (x_old[p] + gam * (y[p] - x_old[p])) + floor_frac;
            x[p] = v;
            sx += v;
        }
        if (sx <= 0.0) sx = 1.0;
        weights.clear();
        rates.clear();
        for (int p : active) {
            weights[p] = x[p] / sx;
            rates[p] = demand_mbps * weights[p];
        }
        last_wf_ms = now_ms;
    }

    // --- Causal Walsh-Hadamard Lock-In SBD (With Asymmetric Pre-Bottleneck Half-Chip Alignment!) ---
    void StepLockIn(const std::vector<int>& active, double now_ms) {
        if (!cfg.enable_lockin || active.size() < 2) return;
        if (graph.has_active_lockin) {
            if (now_ms >= graph.active_lockin.end_ms + graph.active_lockin.drain_ms) {
                EvalLockIn(now_ms);
            }
            return;
        }
        if (now_ms < graph.next_lockin_allowed_ms) return;

        std::vector<int> cong;
        for (int p : active) {
            auto it = graph.path_stats.find(p);
            if (it == graph.path_stats.end() || !it->second.verified) continue;
            const auto& pe = it->second;
            double dec = std::exp(-std::max(0.0, now_ms - pe.last_ts) / 6000.0);
            double tp = PktSerMs(pe.bw_measured ? pe.bw_mbps : 50.0, 1500);
            double q_trig = std::max(3.0 * tp, 1.2 * pe.jitter_ms);
            if (pe.q_stand_ms * dec > q_trig || pe.loss_ewma * dec > 0.003 ||
                pe.ecn_ewma * dec > 0.01 || (now_ms - pe.last_loss_ms) < 1200.0) {
                cong.push_back(p);
            }
        }
        if (cong.size() < 2) return;

        bool any_unclass = false, any_ambig_prev = false;
        for (size_t i = 0; i < cong.size(); ++i) {
            for (size_t j = i + 1; j < cong.size(); ++j) {
                PathPairKey pk(cong[i], cong[j]);
                auto it = graph.sbd_cache.find(pk);
                if (it == graph.sbd_cache.end() || now_ms >= it->second.expiry_ms) {
                    any_unclass = true;
                    if (it != graph.sbd_cache.end() && it->second.status == 0) any_ambig_prev = true;
                }
            }
        }
        if (!any_unclass) return;

        int stage = (cong.size() >= 3 || any_ambig_prev) ? 2 : 1;
        int L = (stage == 1) ? 8 : 16;
        double eps = ((stage == 1) ? 0.16 : 0.18) * cfg.rk.lockin_eps_scale;
        const auto& H = (L == 8) ? H8 : H16;
        double max_srtt = 20.0, max_d0 = 10.0;
        for (int p : cong) {
            const auto& pe = graph.path_stats.at(p);
            max_srtt = std::max(max_srtt, pe.srtt_ms);
            max_d0 = std::max(max_d0, pe.d0_ms);
        }
        double chip_ms = std::max(45.0, std::min(85.0, std::round(1.5 * max_d0)));

        std::vector<int> perm(L);
        std::iota(perm.begin(), perm.end(), 0);
        graph.rng.Shuffle(perm);

        LockInEpoch ep;
        ep.stage = stage;
        ep.L = L;
        ep.eps = eps;
        ep.chip_ms = chip_ms;
        ep.start_ms = now_ms;
        ep.end_ms = now_ms + L * chip_ms;
        ep.drain_ms = std::max(80.0, 1.3 * max_srtt);
        ep.e_bridge = e_bridge;

        std::set<int> used = {0};
        int max_p = std::min<int>(static_cast<int>(cong.size()), L - 4);
        for (int idx = 0; idx < max_p; ++idx) {
            int p = cong[idx];
            int r = idx + 1;
            used.insert(r);
            int sgn = graph.rng.CoinSign();
            std::vector<int> code(L);
            for (int n = 0; n < L; ++n) code[n] = sgn * H[r][perm[n]];
            ep.paths.push_back(p);
            ep.codes[p] = std::move(code);
        }
        for (int r = 1; r < L; ++r) {
            if (!used.count(r)) {
                std::vector<int> nc(L);
                for (int n = 0; n < L; ++n) nc[n] = H[r][perm[n]];
                ep.null_codes.push_back(std::move(nc));
            }
        }
        graph.active_lockin = std::move(ep);
        graph.has_active_lockin = true;
        graph.lockin_epochs_run += 1;
    }

    struct ChipSeries {
        bool valid = false;
        std::vector<double> lvl;
        std::vector<double> slp;
    };

    ChipSeries ExtractSeries(int p, double t0_shifted, int L, double chip_ms) const {
        ChipSeries cs;
        auto it = graph.lockin_rings.find(p);
        if (it == graph.lockin_rings.end() || it->second.Buckets().empty()) return cs;
        double b_ms = it->second.BucketMs();
        std::vector<double> se(L, 0.0), sl(L, 0.0);
        std::vector<int> ce(L, 0), cl(L, 0);
        for (const auto& bk : it->second.Buckets()) {
            double ts = (bk.bid + 0.5) * b_ms;
            double rel = (ts - t0_shifted) / chip_ms;
            if (rel >= 0.0 && rel < L) {
                int n = static_cast<int>(rel);
                double frac = rel - n;
                if (frac < 0.50) { se[n] += bk.sum_val; ce[n] += bk.cnt; }
                else { sl[n] += bk.sum_val; cl[n] += bk.cnt; }
            }
        }
        int filled = 0, tot_cnt = 0;
        double tot_sum = 0.0;
        for (int n = 0; n < L; ++n) {
            int tc = ce[n] + cl[n];
            if (tc > 0) ++filled;
            tot_cnt += tc;
            tot_sum += se[n] + sl[n];
        }
        if (filled < std::max(4, static_cast<int>(0.60 * L))) return cs;
        double m_all = tot_sum / std::max(1, tot_cnt);
        std::vector<double> lvl(L), slp(L);
        for (int n = 0; n < L; ++n) {
            int tc = ce[n] + cl[n];
            lvl[n] = (tc > 0) ? ((se[n] + sl[n]) / tc) : m_all;
            slp[n] = (ce[n] > 0 && cl[n] > 0) ? ((sl[n] / cl[n]) - (se[n] / ce[n])) : 0.0;
        }
        cs.lvl = LinearDetrend(lvl);
        cs.slp = LinearDetrend(slp);
        cs.valid = true;
        return cs;
    }

    double ComputeDirZ(const ChipSeries& cs, const std::vector<int>& c_mod,
                       const std::vector<std::vector<int>>& nulls, int L, double sig_floor = 0.08) const {
        if (!cs.valid) return 0.0;
        double best_z = -1e9;
        for (const auto* ser : {&cs.lvl, &cs.slp}) {
            double s_obs = 0.0;
            for (int n = 0; n < L; ++n) s_obs += (*ser)[n] * c_mod[n];
            s_obs /= L;
            double ns2 = 0.0;
            for (const auto& nc : nulls) {
                double nv = 0.0;
                for (int n = 0; n < L; ++n) nv += (*ser)[n] * nc[n];
                nv /= L;
                ns2 += nv * nv;
            }
            double sig = std::max(sig_floor, std::sqrt(ns2 / std::max<size_t>(1, nulls.size())));
            best_z = std::max(best_z, s_obs / sig);
        }
        return (best_z > -1e8) ? best_z : 0.0;
    }

    void EvalLockIn(double now_ms) {
        if (!graph.has_active_lockin) return;
        LockInEpoch ep = std::move(graph.active_lockin);
        graph.has_active_lockin = false;
        int L = ep.L;
        double chip_ms = ep.chip_ms;
        double t0 = ep.start_ms;

        // Precompute lag-0 series for all paths
        std::unordered_map<int, ChipSeries> ser0;
        for (int p : ep.paths) ser0[p] = ExtractSeries(p, t0, L, chip_ms);

        size_t n_p = ep.paths.size();
        double m_pairs = (n_p >= 2) ? static_cast<double>((n_p * (n_p - 1)) / 2) : 1.0;
        double base_z_th = (((ep.stage == 1) ? 2.75 : 2.25) + ((m_pairs > 1.0) ? (0.15 * std::log(m_pairs)) : 0.0)) * cfg.rk.lockin_z_scale;
        bool any_ambig = false;
        bool re_curate = false;

        for (size_t i = 0; i < ep.paths.size(); ++i) {
            for (size_t j = i + 1; j < ep.paths.size(); ++j) {
                int pi = ep.paths[i], pj = ep.paths[j];
                PathPairKey pk(pi, pj);
                auto cit = graph.sbd_cache.find(pk);
                if (cit != graph.sbd_cache.end() && cit->second.status != 0 && now_ms < cit->second.expiry_ms) {
                    continue;
                }
                if (!ser0[pi].valid || !ser0[pj].valid) {
                    graph.sbd_cache[pk] = {0, now_ms + 40.0};
                    any_ambig = true;
                    continue;
                }

                double d0_i = graph.path_stats.count(pi) ? graph.path_stats.at(pi).d0_ms : 20.0;
                double d0_j = graph.path_stats.count(pj) ? graph.path_stats.at(pj).d0_ms : 20.0;
                double d_diff = std::abs(d0_i - d0_j);

                double bw_i = (graph.path_stats.count(pi) && graph.path_stats.at(pi).bw_measured) ? graph.path_stats.at(pi).bw_mbps : 40.0;
                double bw_j = (graph.path_stats.count(pj) && graph.path_stats.at(pj).bw_measured) ? graph.path_stats.at(pj).bw_mbps : 40.0;
                double sig_f_i = std::max(0.05, 0.25 * PktSerMs(bw_i, 1400));
                double sig_f_j = std::max(0.05, 0.25 * PktSerMs(bw_j, 1400));

                double zij = ComputeDirZ(ser0[pi], ep.codes.at(pj), ep.null_codes, L, sig_f_i);
                double zji = ComputeDirZ(ser0[pj], ep.codes.at(pi), ep.null_codes, L, sig_f_j);
                double z_th = base_z_th;

                // Asymmetric pre-bottleneck delay alignment ONLY when base OWD differs by >= 15ms!
                // When d0_i != d0_j, the true pre-bottleneck shift delta in [-d_diff, +d_diff] shifts
                // pi relative to pj by +delta and pj relative to pi by -delta (coherent pair shift!).
                if (d_diff >= 15.0) {
                    double max_sh = std::min(0.65 * chip_ms, d_diff);
                    double best_pair_min = std::min(zij, zji);
                    double best_ij = zij, best_ji = zji;
                    for (double sh : {-max_sh, -0.5 * max_sh, 0.5 * max_sh, max_sh}) {
                        auto si_s = ExtractSeries(pi, t0 + sh, L, chip_ms);
                        auto sj_s = ExtractSeries(pj, t0 - sh, L, chip_ms);
                        if (!si_s.valid || !sj_s.valid) continue;
                        double a = ComputeDirZ(si_s, ep.codes.at(pj), ep.null_codes, L, sig_f_i);
                        double b = ComputeDirZ(sj_s, ep.codes.at(pi), ep.null_codes, L, sig_f_j);
                        if (std::min(a, b) > best_pair_min) {
                            best_pair_min = std::min(a, b);
                            best_ij = a;
                            best_ji = b;
                        }
                    }
                    zij = best_ij;
                    zji = best_ji;
                    z_th = base_z_th + 0.30;  // Bonferroni-adjusted for 5-grid coherent shift!
                }

                double z_sym = (zij >= 0.5 && zji >= 0.5)
                                   ? ((zij + zji) / std::sqrt(2.0))
                                   : std::min(0.0, (zij + zji) / std::sqrt(2.0));
                auto& hist = graph.lockin_z_hist[pk];
                if (hist.size() >= 4) hist.pop_front();
                hist.emplace_back(now_ms, z_sym);
                double sum_v = 0.0;
                int cnt_v = 0;
                for (const auto& hv : hist) {
                    if ((now_ms - hv.first) <= 20000.0) { sum_v += hv.second; ++cnt_v; }
                }
                double z_st = (cnt_v > 0) ? (sum_v / std::sqrt(static_cast<double>(cnt_v))) : 0.0;
                bool confirmed = (zij >= z_th && zji >= z_th) ||
                                 (cnt_v >= 2 && std::min(zij, zji) >= 0.72 * z_th && z_st >= 1.65 * z_th);
                if (confirmed) {
                    graph.lockin_confirmed_pairs += 1;
                    if (graph.first_sbd_confirm_ms < 0.0) graph.first_sbd_confirm_ms = now_ms;
                    graph.sbd_cache[pk] = {1, now_ms + 24000.0};
                    // SCION Visibility Boundary: avoidable shared non-bridge inter-AS edges -> sbl_edges!
                    const auto& ui = path_catalog.at(pi).undir_edges;
                    const auto& uj = path_catalog.at(pj).undir_edges;
                    std::vector<ScionEdge> shared_u;
                    for (const auto& ue : ui) {
                        if (!ep.e_bridge.count(ue) && std::binary_search(uj.begin(), uj.end(), ue)) {
                            shared_u.push_back(ue);
                        }
                    }
                    if (!shared_u.empty()) {
                        for (const auto& ue : shared_u) graph.sbl_edges[ue] = now_ms + 24000.0;
                        graph.lockin_sbl_detections += 1;
                        re_curate = true;
                    }
                    graph.latent_pairs[pk] = now_ms + 24000.0;
                } else if (std::max(zij, zji) <= 0.90 && (ep.stage == 2 || cnt_v >= 2)) {
                    graph.sbd_cache[pk] = {-1, now_ms + 22000.0};
                    graph.latent_pairs.erase(pk);
                } else {
                    graph.sbd_cache[pk] = {0, now_ms + 40.0};
                    any_ambig = true;
                }
            }
        }
        if (re_curate) last_curate_ms = -1e9;
        graph.next_lockin_allowed_ms = now_ms + (any_ambig ? 40.0 : graph.rng.Uniform(250.0, 750.0));
    }
};

}  // namespace sapex_v3
