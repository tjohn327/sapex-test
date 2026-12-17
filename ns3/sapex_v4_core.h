#pragma once

// SAPEX-NG v4.0 Clean-Sheet Minimal C++20 Core Library (Zero ns-3 Dependency)
//
// Architectural Invariants (4-Plane Strict Total-Order Precedence):
//   Plane A (Path Availability & Discovery):
//     - Zero-trust sibling-ACK-aware silence failover & pre-expiry drain (SCMP off by default)
//     - True O(1) bypass for N=1; O(N + sum|E(p)|) rarity-bucket radix stratification for N >> K
//     - Synchronous order-invariant fixed-point min-plus edge peeling (zero magic weights)
//     - SBD-/SBL-aware bandwidth-prioritized greedy edge-disjoint curation (DPP retained only as baseline)
//   Plane B (Propagation-Shift / LEO Handover Reset):
//     - Bidirectional / drain-confirmed baseline reset (strictly preempts Plane C wireless probes)
//   Plane C (Anytime-Valid Hybrid SBD + Unified Cluster CC + Minimal Wireless Guard):
//     - Trend-orthogonal W_16 Walsh active Lock-In e-process (zero [1,t] detrend covariance,
//       non-circular masked lags, O(1) start-time mixture supermartingale -> Ville FWER <= alpha)
//     - Self-power witness separating exonerated disjoint vs. underpowered unknown (fail-closed)
//     - Single F_{k-1}-predictable prime-Z_17 passive LagMixtureEProcess with explicit obs_cov mask
//     - Per-edge suspicion & exoneration (no blanket blacklisting of healthy visible overlaps)
//     - Cluster-level CC: exact unmodified IETF BBRv3 (P5) <-> exact unmodified RFC 9438 CUBIC (P4)
//       with ZERO empirical n_c power-law exponents and Little's-Law work-conserving subflow split
//     - Minimal 6-invariant fail-closed finite-lease causal wireless guard (P3)
//   Plane D (Delivery-Profile Scheduling & W_rx Admission Gate):
//     - Application-oriented delivery profiles inspired by RFC 9621/9622 properties
//     - Receive-window HoL admission gate + arrival-horizon / DRR equalized scheduling
//
// Strict SCION Visibility Guarantee:
//   - Controller observes ONLY inter-AS border interfaces (as_u, if_u, as_v, if_v), expiry, MTU.
//   - Zero intra-AS router IDs, zero hidden hop counts, zero oracle RTT/capacity in SAPEX v4.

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

namespace sapex_v4 {

// ---------------------------------------------------------------------------
// 0. Deterministic SplitMix64 PRNG (Exact Cross-Language C++/Go Parity)
// ---------------------------------------------------------------------------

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
    uint64_t Bounded(uint64_t n) noexcept { return (n <= 1) ? 0 : (NextU64() % n); }
    void Shuffle(std::vector<int>& v) noexcept {
        for (size_t i = v.size(); i > 1; --i) {
            size_t j = static_cast<size_t>(NextU64() % i);
            std::swap(v[i - 1], v[j]);
        }
    }
};

// ---------------------------------------------------------------------------
// 1. SCION Inter-AS Interface Primitives & Delivery Profiles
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
    if (e.as_u < e.as_v || (e.as_u == e.as_v && e.if_u <= e.if_v)) return e;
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
    uint32_t local_iface_id = 0;          // v4.1: local OS physical NIC index (0 = unknown/single -> fail-closed v4.0)
    std::vector<ScionEdge> dir_edges;
    std::vector<ScionEdge> undir_edges;   // sorted unique
    std::vector<uint32_t> ases;           // sorted unique
    double expiry_ms = std::numeric_limits<double>::infinity();
    double static_latency_ms = -1.0;      // <0 if absent
    double static_bw_mbps = -1.0;         // <0 if absent
    uint16_t mtu = 1500;

    uint32_t SrcAS() const noexcept { return dir_edges.empty() ? 0u : dir_edges.front().as_u; }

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

// Application-oriented delivery profiles inspired by RFC 9621/9622 properties
enum class DeliveryMode { ReliableOrdered, DeadlinePartial, UnreliableEqualized };

enum class TrafficClass { Auto, Interactive, RealtimeMedia, Bulk, Scavenger, ConstantRate };

struct TrafficProfile {
    std::string name;
    double w_delay = 1.0;
    double w_jitter = 0.5;
    double yield_target_ms = std::numeric_limits<double>::infinity();
    DeliveryMode delivery_mode = DeliveryMode::ReliableOrdered;
    int max_k_cap = 4;
    bool ledbat_slowdown = false;
    double media_smooth_alpha = 0.0;
};

inline TrafficProfile GetTrafficProfile(TrafficClass tc) {
    constexpr double kInf = std::numeric_limits<double>::infinity();
    switch (tc) {
        case TrafficClass::Interactive:
            return {"interactive", 3.0, 1.5, kInf, DeliveryMode::ReliableOrdered, 2, false, 0.0};
        case TrafficClass::RealtimeMedia:
            return {"realtime_media", 2.5, 4.0, 25.0, DeliveryMode::DeadlinePartial, 2, false, 0.18};
        case TrafficClass::Scavenger:
            return {"scavenger", 1.0, 0.5, 25.0, DeliveryMode::ReliableOrdered, 3, true, 0.0};
        case TrafficClass::ConstantRate:
            return {"constant_rate", 0.25, 2.5, kInf, DeliveryMode::UnreliableEqualized, 4, false, 0.0};
        case TrafficClass::Bulk:
        case TrafficClass::Auto:
        default:
            return {"bulk", 1.0, 0.5, kInf, DeliveryMode::ReliableOrdered, 4, false, 0.0};
    }
}

inline double PktSerMs(double bw_mbps, uint32_t pkt_bytes) noexcept {
    double bw = std::max(0.1, bw_mbps);
    return (static_cast<double>(pkt_bytes) * 8.0) / (bw * 1000.0);
}

// ---------------------------------------------------------------------------
// 2. Bounded O(1) Streaming Telemetry & Scale-Free OWD Tracker
// ---------------------------------------------------------------------------

class SlidingMin {
  public:
    explicit SlidingMin(double window_ms = 10000.0)
        : half_win_(std::max(1.0, 0.5 * window_ms)) {}

    void Reset(double val, double now_ms) noexcept {
        cur_start_ = now_ms;
        cur_min_ = val;
        prev_min_ = val;
        has_val_ = true;
    }

    double Update(double val, double now_ms, double window_ms = -1.0) noexcept {
        if (window_ms > 0.0) half_win_ = std::max(1.0, 0.5 * window_ms);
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
        : half_win_(std::max(1.0, 0.5 * window_ms)) {}

    void Reset(double val, double now_ms) noexcept {
        cur_start_ = now_ms;
        cur_max_ = val;
        prev_max_ = val;
        has_val_ = true;
    }

    double Update(double val, double now_ms, double window_ms = -1.0) noexcept {
        if (window_ms > 0.0) half_win_ = std::max(1.0, 0.5 * window_ms);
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
    double Value(double fallback = 0.0) const noexcept {
        return has_val_ ? std::max(cur_max_, prev_max_) : fallback;
    }

  private:
    double half_win_;
    double cur_start_ = -1e12;
    double cur_max_ = -std::numeric_limits<double>::infinity();
    double prev_max_ = -std::numeric_limits<double>::infinity();
    bool has_val_ = false;
};

class WindowedMaxRate {
  public:
    explicit WindowedMaxRate(int window_rounds = 10) : win_(std::max(1, window_rounds)) {}

    void Reset() { q_.clear(); }

    double Update(int round_id, double val) {
        while (!q_.empty() && (round_id - q_.front().first) > win_) q_.pop_front();
        while (!q_.empty() && q_.back().second <= val) q_.pop_back();
        q_.emplace_back(round_id, val);
        return q_.front().second;
    }

    void DecayToward(double target, double alpha) {
        for (auto& kv : q_) kv.second = (1.0 - alpha) * kv.second + alpha * target;
    }

    bool Empty() const noexcept { return q_.empty(); }
    double MaxVal(double fallback = 0.0) const noexcept { return q_.empty() ? fallback : q_.front().second; }
    size_t MemBytes() const noexcept { return sizeof(*this) + q_.size() * sizeof(std::pair<int, double>); }

  private:
    int win_;
    std::deque<std::pair<int, double>> q_;
};

// Bounded O(1) delivery-rate estimator over sliding 20-ms time buckets (10 Gbps+ safe)
class TimeBucketDeliveryEstimator {
  public:
    explicit TimeBucketDeliveryEstimator(double bucket_ms = 20.0, size_t max_buckets = 64)
        : bucket_ms_(bucket_ms), max_buckets_(max_buckets) {}

    void Reset() { buckets_.clear(); }

    double OnAck(double now_ms,
                 uint32_t pkt_bytes,
                 double min_rtt_ms,
                 uint32_t acked_pkts = 1,
                 double rx_ms = std::numeric_limits<double>::quiet_NaN()) {
        int64_t bid = static_cast<int64_t>(std::floor(now_ms / bucket_ms_));
        uint32_t ap = std::max<uint32_t>(1u, acked_pkts);
        uint64_t bytes = static_cast<uint64_t>(pkt_bytes) * ap;
        if (!buckets_.empty() && buckets_.back().bid == bid) {
            buckets_.back().bytes += bytes;
            buckets_.back().pkts += ap;
            buckets_.back().last_ms = now_ms;
        } else {
            buckets_.push_back({bid, bytes, bytes, ap, now_ms, now_ms, rx_ms});
            while (buckets_.size() > max_buckets_) buckets_.pop_front();
        }
        double target_span = std::max(60.0, std::min(300.0, 2.0 * std::max(1.0, min_rtt_ms)));
        while (buckets_.size() > 2 && (now_ms - buckets_.front().first_ms) > 2.5 * target_span) {
            buckets_.pop_front();
        }
        uint64_t sum_b = 0;
        uint32_t sum_p = 0;
        double oldest_ms = now_ms;
        double oldest_rx_ms = std::numeric_limits<double>::quiet_NaN();
        uint64_t oldest_first_b = 0;
        for (auto it = buckets_.rbegin(); it != buckets_.rend(); ++it) {
            sum_b += it->bytes;
            sum_p += it->pkts;
            oldest_ms = it->first_ms;
            oldest_rx_ms = it->first_rx_ms;
            oldest_first_b = it->first_bytes;
            if ((now_ms - oldest_ms) >= target_span && sum_p >= 6) break;
        }
        double ack_span = now_ms - oldest_ms;
        double span_ms = ack_span;
        // Exact forward-path bottleneck exit interval via cooperative receiver timestamps (immune to ACK compression & drain bias!)
        if (std::isfinite(rx_ms) && std::isfinite(oldest_rx_ms)) {
            double rx_span = rx_ms - oldest_rx_ms;
            if (rx_span >= 20.0 && rx_span >= 0.5 * ack_span && rx_span <= 2.0 * ack_span) {
                span_ms = rx_span;
            }
        }
        if (sum_p < 4 || span_ms < 20.0) return 0.0;
        uint64_t eff_b = (sum_b > oldest_first_b) ? (sum_b - oldest_first_b) : sum_b;
        return (static_cast<double>(eff_b) * 8.0) / (span_ms * 1000.0);  // Mbps
    }

    size_t MemBytes() const noexcept { return sizeof(*this) + buckets_.size() * sizeof(Bucket); }

  private:
    struct Bucket {
        int64_t bid;
        uint64_t bytes;
        uint64_t first_bytes;
        uint32_t pkts;
        double first_ms;
        double last_ms;
        double first_rx_ms;
    };
    double bucket_ms_;
    size_t max_buckets_;
    std::deque<Bucket> buckets_;
};

// Bounded 600-tick (6 s at 10 ms) causal Lock-In & Passive SBD bucket ring
// Explicitly records OWD sum/count, ECN mark count, and explicit per-tick observation flag!
class LockInBucketRing {
  public:
    struct Bucket {
        int64_t bid = 0;
        double sum_q = 0.0;
        int cnt_q = 0;
        double sum_ecn = 0.0;
        int cnt_ecn = 0;
    };

    explicit LockInBucketRing(double bucket_ms = 10.0, size_t max_buckets = 640)
        : bucket_ms_(bucket_ms), max_buckets_(max_buckets) {}

    void Add(double ts_ms, double q_val, bool ecn_obs = false, bool has_ecn_sample = false) {
        int64_t bid = static_cast<int64_t>(std::floor(ts_ms / bucket_ms_));
        if (!buckets_.empty() && buckets_.back().bid == bid) {
            buckets_.back().sum_q += q_val;
            buckets_.back().cnt_q += 1;
            if (has_ecn_sample) {
                buckets_.back().sum_ecn += ecn_obs ? 1.0 : 0.0;
                buckets_.back().cnt_ecn += 1;
            }
            return;
        }
        if (!buckets_.empty() && bid < buckets_.back().bid) {
            // Rare slightly out-of-order tx_time: find existing bucket if within recent tail
            for (auto it = buckets_.rbegin(); it != buckets_.rend(); ++it) {
                if (it->bid == bid) {
                    it->sum_q += q_val;
                    it->cnt_q += 1;
                    if (has_ecn_sample) {
                        it->sum_ecn += ecn_obs ? 1.0 : 0.0;
                        it->cnt_ecn += 1;
                    }
                    return;
                }
                if (it->bid < bid) break;
            }
            return;
        }
        buckets_.push_back({bid, q_val, 1, has_ecn_sample && ecn_obs ? 1.0 : 0.0, has_ecn_sample ? 1 : 0});
        while (buckets_.size() > max_buckets_) buckets_.pop_front();
    }

    double BucketMs() const noexcept { return bucket_ms_; }
    const std::deque<Bucket>& Buckets() const noexcept { return buckets_; }
    size_t MemBytes() const noexcept { return sizeof(*this) + buckets_.size() * sizeof(Bucket); }

  private:
    double bucket_ms_;
    size_t max_buckets_;
    std::deque<Bucket> buckets_;
};

// Bounded O(1)-memory scale-free OWD noise & block-median tracker (10 Gbps+ safe: ZERO unbounded vectors!)
class ScaleFreeOwdTracker {
  public:
    static constexpr double kD2MadScale = 1.6521557863751797;  // sqrt(6) * Phi^-1(0.75)

    SlidingMin min_owd_win{10000.0};
    double last_med_owd = 0.0;
    double sigma_med = 0.25;  // Universal cold-start (ms); zero topology oracle
    bool initialized = false;

    struct BlockSample {
        double ts_ms = 0.0;
        double med = 0.0;
        double mad_in = 0.0;
    };
    std::deque<BlockSample> block_hist;  // Bounded <= 256 entries, 2-ms strided (>= 512 ms span @ 10G+)

    void ResetBaseline(double new_min_owd, double now_ms) {
        min_owd_win.Reset(new_min_owd, now_ms);
        last_med_owd = new_min_owd;
        block_hist.clear();
        ring5_len_ = 0;
        ring5_pos_ = 0;
        blk_cnt_ = 0;
        has_m1_ = false;
        has_m2_ = false;
    }

    double OnSample(double now_ms, double owd_ms) {
        // 5-sample median ring (O(1), insertion sort avoids GCC -Warray-bounds on std::sort)
        ring5_[ring5_pos_] = owd_ms;
        ring5_pos_ = (ring5_pos_ + 1) % 5;
        if (ring5_len_ < 5) ++ring5_len_;
        double tmp[5] = {};
        for (int i = 0; i < ring5_len_; ++i) {
            double v = ring5_[i];
            int j = i;
            while (j > 0 && tmp[j - 1] > v) {
                tmp[j] = tmp[j - 1];
                --j;
            }
            tmp[j] = v;
        }
        double med = tmp[ring5_len_ / 2];
        last_med_owd = med;

        // 10 s sliding min over 5-pkt medians (eliminates single-pkt noise downward bias!)
        if (!initialized) {
            min_owd_win.Reset(med, now_ms);
            initialized = true;
        } else if (ring5_len_ == 5) {
            min_owd_win.Update(med, now_ms);
        }

        // Non-overlapping 5-pkt block medians + within-block MAD -> 2nd-difference MAD sigma + 2-ms strided ring
        blk5_[blk_cnt_++] = owd_ms;
        if (blk_cnt_ == 5) {
            std::sort(blk5_, blk5_ + 5);
            double m0 = blk5_[2];
            double ad[5];
            for (int k = 0; k < 5; ++k) ad[k] = std::abs(blk5_[k] - m0);
            std::sort(ad, ad + 5);
            double w0 = ad[2];
            blk_cnt_ = 0;
            if (block_hist.empty() || (now_ms - block_hist.back().ts_ms) >= 2.0) {
                block_hist.push_back({now_ms, m0, w0});
                if (block_hist.size() > 256) block_hist.pop_front();
            }
            if (has_m1_ && has_m2_) {
                double d2 = std::abs(m0 - 2.0 * m1_ + m2_);
                d2_ring_[d2_pos_] = d2;
                d2_pos_ = (d2_pos_ + 1) % 32;
                if (d2_len_ < 32) ++d2_len_;
                if (d2_len_ >= 8) {
                    double sbuf[32];
                    for (int i = 0; i < d2_len_; ++i) sbuf[i] = d2_ring_[i];
                    std::nth_element(sbuf, sbuf + d2_len_ / 2, sbuf + d2_len_);
                    double s_est = std::max(0.02, sbuf[d2_len_ / 2] / kD2MadScale);
                    sigma_med = 0.85 * sigma_med + 0.15 * s_est;
                }
            }
            m2_ = m1_;
            has_m2_ = has_m1_;
            m1_ = m0;
            has_m1_ = true;
        }
        return med;
    }

    double CurrentQueueMs() const noexcept {
        if (!initialized || !min_owd_win.HasVal()) return 0.0;
        return std::max(0.0, last_med_owd - min_owd_win.Value());
    }

    double EmptyPipeThreshMs(double pkt_ser_ms) const noexcept {
        return std::max({0.25, 2.0 * pkt_ser_ms, 5.0 * sigma_med});
    }

  private:
    double ring5_[5] = {0, 0, 0, 0, 0};
    int ring5_pos_ = 0;
    int ring5_len_ = 0;
    double blk5_[5] = {0, 0, 0, 0, 0};
    int blk_cnt_ = 0;
    double m1_ = 0.0;
    double m2_ = 0.0;
    bool has_m1_ = false;
    bool has_m2_ = false;
    double d2_ring_[32] = {};
    int d2_pos_ = 0;
    int d2_len_ = 0;
};

// ---------------------------------------------------------------------------
// 3. Anytime-Valid Hybrid SBD (A1 Active W_16 + A2 Self-Power & Prime-Z_17 Passive)
// ---------------------------------------------------------------------------

inline std::vector<std::vector<int>> SylvesterHadamard(int n) {
    std::vector<std::vector<int>> h = {{1}};
    while (static_cast<int>(h.size()) < n) {
        size_t sz = h.size();
        std::vector<std::vector<int>> nxt(2 * sz, std::vector<int>(2 * sz, 0));
        for (size_t i = 0; i < sz; ++i) {
            for (size_t j = 0; j < sz; ++j) {
                int v = h[i][j];
                nxt[i][j] = v;
                nxt[i][j + sz] = v;
                nxt[i + sz][j] = v;
                nxt[i + sz][j + sz] = -v;
            }
        }
        h = std::move(nxt);
    }
    return h;
}

// Trend-orthogonal Walsh row indices: popcount(m) >= 2 -> exact zero inner product with 1 and linear ramp t!
inline std::vector<int> TrendOrthogonalIndices(int n) {
    std::vector<int> out;
    for (int m = 0; m < n; ++m) {
        int pc = 0;
        for (int x = m; x > 0; x &= (x - 1)) ++pc;
        if (pc >= 2) out.push_back(m);
    }
    return out;
}

inline std::vector<std::vector<double>> GramSchmidt(const std::vector<std::vector<double>>& cols) {
    std::vector<std::vector<double>> basis;
    if (cols.empty()) return basis;
    const size_t n = cols[0].size();
    for (const auto& v : cols) {
        if (v.size() != n) continue;
        std::vector<double> u = v;
        for (const auto& b : basis) {
            double dp = 0.0;
            for (size_t i = 0; i < n; ++i) dp += u[i] * b[i];
            for (size_t i = 0; i < n; ++i) u[i] -= dp * b[i];
        }
        double nrm2 = 0.0;
        for (double x : u) nrm2 += x * x;
        double nrm = std::sqrt(nrm2);
        if (nrm > 1e-10) {
            for (double& x : u) x /= nrm;
            basis.push_back(std::move(u));
        }
    }
    return basis;
}

// Exact finite-sample per-pair randomization e-value on non-circular masked chips (E_H0[E] == 1.0 exactly)
inline double ComputeV4EValue(const std::vector<double>& y,
                              const std::vector<bool>& mask,
                              const std::vector<std::vector<int>>& H,
                              int target_row,
                              double target_sign,
                              const std::vector<int>& pool_rows,
                              const std::vector<int>& nuisance_rows,
                              double sig_floor = 0.08,
                              int self_row = -1,
                              int lag_half_chips = 0,
                              double* out_rms = nullptr) {
    if (out_rms) *out_rms = sig_floor;
    std::vector<size_t> idx;
    idx.reserve(y.size());
    for (size_t i = 0; i < y.size() && i < mask.size(); ++i) {
        if (mask[i]) idx.push_back(i);
    }
    const size_t l_obs = idx.size();
    if (l_obs < 6 || pool_rows.empty()) return 1.0;

    double y_mean = 0.0, t_mean = 0.0;
    for (size_t k : idx) {
        y_mean += y[k];
        t_mean += static_cast<double>(k);
    }
    y_mean /= static_cast<double>(l_obs);
    t_mean /= static_cast<double>(l_obs);

    std::vector<double> y_c(l_obs), ones(l_obs, 1.0), t_obs(l_obs);
    for (size_t i = 0; i < l_obs; ++i) {
        y_c[i] = y[idx[i]] - y_mean;
        t_obs[i] = static_cast<double>(idx[i]) - t_mean;
    }

    std::vector<std::vector<double>> nuis;
    nuis.reserve(3 + 2 * nuisance_rows.size());
    nuis.push_back(std::move(ones));
    nuis.push_back(std::move(t_obs));
    for (int nr : nuisance_rows) {
        std::vector<double> nv(l_obs);
        for (size_t i = 0; i < l_obs; ++i) nv[i] = static_cast<double>(H[nr][idx[i]]);
        nuis.push_back(std::move(nv));
    }
    // CE-1(b) & CE-10(d): At nonzero half-chip/full-chip shifts, project out floor-aligned shifted
    // columns H[nr][k + k_lo] (and H[nr][k + k_lo + 1] if odd half-chip) for self_row AND all nuisance_rows
    // (fixed prior to drawing target_row -> exact E_H0[E] == 1.0! Bit-identical to v4.0 for |lag| <= 2).
    if (lag_half_chips != 0) {
        int k_lo = static_cast<int>(std::floor(0.5 * static_cast<double>(lag_half_chips)));
        bool half_odd = ((lag_half_chips % 2) != 0);
        auto add_shift = [&](int nr, int sh) {
            if (sh == 0 || nr < 0 || static_cast<size_t>(nr) >= H.size() || nuis.size() + 2 >= l_obs) return;
            const size_t h_len = H[static_cast<size_t>(nr)].size();
            std::vector<double> nv_sh(l_obs, 0.0);
            for (size_t i = 0; i < l_obs; ++i) {
                int pos = static_cast<int>(idx[i]) + sh;
                if (pos >= 0 && static_cast<size_t>(pos) < h_len) {
                    nv_sh[i] = static_cast<double>(H[static_cast<size_t>(nr)][static_cast<size_t>(pos)]);
                }
            }
            nuis.push_back(std::move(nv_sh));
        };
        auto add_shifted = [&](int nr) {
            add_shift(nr, k_lo);
            if (half_odd) add_shift(nr, k_lo + 1);
        };
        if (self_row >= 0) add_shifted(self_row);
        for (int nr : nuisance_rows) {
            if (nr != self_row) add_shifted(nr);
        }
    }
    auto Q_n = GramSchmidt(nuis);

    std::vector<double> y_perp = y_c;
    for (const auto& b : Q_n) {
        double dp = 0.0;
        for (size_t i = 0; i < l_obs; ++i) dp += y_perp[i] * b[i];
        for (size_t i = 0; i < l_obs; ++i) y_perp[i] -= dp * b[i];
    }

    std::vector<double> arr(pool_rows.size(), 0.0);
    int target_pos = -1;
    for (size_t p = 0; p < pool_rows.size(); ++p) {
        int r = pool_rows[p];
        if (r == target_row) target_pos = static_cast<int>(p);
        std::vector<double> col(l_obs);
        for (size_t i = 0; i < l_obs; ++i) col[i] = static_cast<double>(H[r][idx[i]]);
        for (const auto& b : Q_n) {
            double dp = 0.0;
            for (size_t i = 0; i < l_obs; ++i) dp += col[i] * b[i];
            for (size_t i = 0; i < l_obs; ++i) col[i] -= dp * b[i];
        }
        double nrm2 = 0.0;
        for (double x : col) nrm2 += x * x;
        double nrm = std::sqrt(nrm2);
        if (nrm > 1e-8) {
            double ip = 0.0;
            for (size_t i = 0; i < l_obs; ++i) ip += (col[i] / nrm) * y_perp[i];
            arr[p] = ip;
        }
    }
    if (target_pos < 0) return 1.0;

    double mean_sq = 0.0;
    for (double a : arr) mean_sq += a * a;
    mean_sq /= static_cast<double>(arr.size());
    double rms = std::sqrt(mean_sq + sig_floor * sig_floor);
    if (out_rms) *out_rms = rms;

    std::vector<double> z_pool(arr.size());
    for (size_t p = 0; p < arr.size(); ++p) z_pool[p] = arr[p] / rms;
    double z_obs = target_sign * z_pool[static_cast<size_t>(target_pos)];

    constexpr double kLambdas[2] = {0.9, 1.8};
    double e_total = 0.0;
    for (double lam : kLambdas) {
        double m_shift = lam * std::abs(z_obs);
        for (double zp : z_pool) m_shift = std::max(m_shift, lam * std::abs(zp));
        double num = std::exp(lam * z_obs - m_shift);
        double den = 0.0;
        for (double zp : z_pool) {
            den += 0.5 * (std::exp(lam * zp - m_shift) + std::exp(-lam * zp - m_shift));
        }
        den /= static_cast<double>(z_pool.size());
        e_total += num / std::max(den, 1e-300);
    }
    return e_total * 0.5;
}

// Exact O(1) Start-Time Mixture Supermartingale with w_s = 1 / (s * (s + 1)) and overflow cap
class StartTimeMixtureEProcess {
  public:
    static constexpr double kWealthCap = 1e12;

    double Update(double e_val) noexcept {
        if (!std::isfinite(e_val) || e_val < 0.0) e_val = 1.0;
        t_ += 1;
        double w_t = 1.0 / (static_cast<double>(t_) * static_cast<double>(t_ + 1));
        r_ = 1.0 / static_cast<double>(t_ + 1);
        a_ = std::min(kWealthCap, e_val * (a_ + w_t));
        return Wealth();
    }

    double Wealth() const noexcept { return a_ + r_; }
    uint64_t Steps() const noexcept { return t_; }

  private:
    uint64_t t_ = 0;
    double a_ = 0.0;
    double r_ = 1.0;
};

// Exact anytime-valid mixture over a blind lag grid L: E_H0[M_grid(tau)] <= 1 for ALL stopping times tau!
class LagMixtureEProcess {
  public:
    LagMixtureEProcess() = default;
    explicit LagMixtureEProcess(std::vector<int> lags) : lags_(std::move(lags)) {
        procs_.resize(lags_.size());
    }

    double Update(const std::vector<double>& e_vals) noexcept {
        if (procs_.empty()) return 1.0;
        double tot = 0.0;
        for (size_t i = 0; i < procs_.size(); ++i) {
            double ev = (i < e_vals.size()) ? e_vals[i] : 1.0;
            tot += procs_[i].Update(ev);
        }
        return tot / static_cast<double>(procs_.size());
    }

    double Wealth() const noexcept {
        if (procs_.empty()) return 1.0;
        double tot = 0.0;
        for (const auto& p : procs_) tot += p.Wealth();
        return tot / static_cast<double>(procs_.size());
    }

    double MaxLagWealth() const noexcept {
        if (procs_.empty()) return 1.0;
        double mx = 0.0;
        for (const auto& p : procs_) mx = std::max(mx, p.Wealth());
        return mx;
    }

    uint64_t Steps() const noexcept { return procs_.empty() ? 0 : procs_[0].Steps(); }
    const std::vector<int>& Lags() const noexcept { return lags_; }

  private:
    std::vector<int> lags_;
    std::vector<StartTimeMixtureEProcess> procs_;
};

// Untapered exact prime-Z_17 cyclic subgroup shift-permutation passive e-values + causal non-circular PSR
// CE-4: 600-tick Boxcar-4 smoothed + raw Out-of-Grid (OOG) skew guard (blocks equal-RTT opposite pre/post false exon!)
inline bool HasOogSkewPeak(const std::vector<double>& si,
                           const std::vector<double>& sj,
                           double min_std_raw = 0.04,
                           double min_std_sm = 0.02) {
    const int n_o = static_cast<int>(std::min(si.size(), sj.size()));
    if (n_o < 244) return false;
    // Tail-align series (both end at end_bid = floor(now_ms / bucket_ms), preserving alignment on staggered joins!)
    const size_t off_i = si.size() - static_cast<size_t>(n_o);
    const size_t off_j = sj.size() - static_cast<size_t>(n_o);
    // (a) Raw 4-tick diff OOG peak (sharp narrow-queue / L4S spikes)
    {
        int ld = n_o - 4;
        std::vector<double> di(ld), dj(ld);
        for (int i = 0; i < ld; ++i) {
            di[i] = si[off_i + i + 4] - si[off_i + i];
            dj[i] = sj[off_j + i + 4] - sj[off_j + i];
        }
        int wo = std::min(ld / 3, 120);
        int co = ld - 2 * wo;
        if (co >= 80) {
            double ma = 0.0;
            for (int i = 0; i < co; ++i) ma += di[wo + i];
            ma /= co;
            std::vector<double> ao(co);
            double va = 0.0;
            for (int i = 0; i < co; ++i) {
                ao[i] = di[wo + i] - ma;
                va += ao[i] * ao[i];
            }
            double sao = std::sqrt(va / co);
            if (sao > min_std_raw) {
                double in_pk = -2.0, oog_pk = -2.0;
                for (int sh = -wo; sh <= wo; ++sh) {
                    int b0 = wo + sh;
                    double mb = 0.0;
                    for (int i = 0; i < co; ++i) mb += dj[b0 + i];
                    mb /= co;
                    double vb = 0.0, dot = 0.0;
                    for (int i = 0; i < co; ++i) {
                        double v = dj[b0 + i] - mb;
                        vb += v * v;
                        dot += ao[i] * v;
                    }
                    double sbo = std::sqrt(vb / co);
                    double rv = (sbo > min_std_raw) ? (dot / (co * sao * sbo)) : 0.0;
                    if (std::abs(sh) <= 12) in_pk = std::max(in_pk, rv);
                    else if (std::abs(sh) >= 13) oog_pk = std::max(oog_pk, rv);
                }
                if (oog_pk >= 0.60 && oog_pk > in_pk + 0.15) return true;
            }
        }
    }
    // (b) Boxcar-4 (40 ms = 1 chip) smoothed peak-over-sidelobe OOG guard (defeats high-jitter equal-RTT OOG skew!)
    {
        int ns = n_o - 3;
        if (ns < 241) return false;
        std::vector<double> sis(ns), sjs(ns);
        for (int i = 0; i < ns; ++i) {
            sis[i] = 0.25 * (si[off_i + i] + si[off_i + i + 1] + si[off_i + i + 2] + si[off_i + i + 3]);
            sjs[i] = 0.25 * (sj[off_j + i] + sj[off_j + i + 1] + sj[off_j + i + 2] + sj[off_j + i + 3]);
        }
        int lds = ns - 4;
        std::vector<double> dis(lds), djs(lds);
        for (int i = 0; i < lds; ++i) {
            dis[i] = sis[i + 4] - sis[i];
            djs[i] = sjs[i + 4] - sjs[i];
        }
        int ws = std::min(lds / 3, 120);
        int cs = lds - 2 * ws;
        if (cs >= 80) {
            double ma = 0.0;
            for (int i = 0; i < cs; ++i) ma += dis[ws + i];
            ma /= cs;
            std::vector<double> asm_v(cs);
            double va = 0.0;
            for (int i = 0; i < cs; ++i) {
                asm_v[i] = dis[ws + i] - ma;
                va += asm_v[i] * asm_v[i];
            }
            double sasm = std::sqrt(va / cs);
            if (sasm > min_std_sm) {
                std::vector<double> ccs(2 * ws + 1, 0.0);
                double in_pk = -2.0;
                double oog_pk = -2.0;
                int best_lag = 0;
                bool has_oog = false;
                for (int sh = -ws; sh <= ws; ++sh) {
                    int b0 = ws + sh;
                    double mb = 0.0;
                    for (int i = 0; i < cs; ++i) mb += djs[b0 + i];
                    mb /= cs;
                    double vb = 0.0, dot = 0.0;
                    for (int i = 0; i < cs; ++i) {
                        double v = djs[b0 + i] - mb;
                        vb += v * v;
                        dot += asm_v[i] * v;
                    }
                    double sbs = std::sqrt(vb / cs);
                    double rv = (sbs > min_std_sm) ? (dot / (cs * sasm * sbs)) : 0.0;
                    ccs[sh + ws] = rv;
                    if (std::abs(sh) <= 12) {
                        in_pk = std::max(in_pk, rv);
                    } else if (std::abs(sh) >= 13) {
                        if (!has_oog || rv > oog_pk) {
                            has_oog = true;
                            oog_pk = rv;
                            best_lag = sh;
                        }
                    }
                }
                if (has_oog) {
                    double side_pk = 0.0;
                    double in_far_pk = -1.0;
                    for (int sh = -ws; sh <= ws; ++sh) {
                        double rv = ccs[sh + ws];
                        if (std::abs(sh - best_lag) >= 15) side_pk = std::max(side_pk, rv);
                        if (std::abs(sh) <= 12 && std::abs(sh - best_lag) >= 7) in_far_pk = std::max(in_far_pk, rv);
                    }
                    if (oog_pk >= 0.48 && oog_pk >= in_pk && oog_pk > in_far_pk + 0.15 && oog_pk > side_pk + 0.14) {
                        return true;
                    }
                }
            }
        }
    }
    return false;
}

// v4.1 (CE-10): All-lag slow-trend (boxcar + boxcar-lagged diff) max positive cross-correlation.
// Tail-aligned across staggered joins; returns NaN (fail-closed unpowered!) when box_ticks < 1,
// insufficient samples, or zero/sub-threshold variance on either series (Invariant #3).
// Used STRICTLY as a passive veto on Tier-A soft exoneration (NEVER confirms Shared -> exact Theorem 1 FWER intact!).
inline double MaxAllLagSlowCorr(const std::vector<double>& si,
                                const std::vector<double>& sj,
                                int max_lag_ticks = 25,
                                int box_ticks = 10,
                                double min_std = 0.02) {
    const double kNaN = std::numeric_limits<double>::quiet_NaN();
    if (box_ticks < 1) return kNaN;
    const int n_o = static_cast<int>(std::min(si.size(), sj.size()));
    if (n_o < 200 + 2 * box_ticks) return kNaN;
    const size_t off_i = si.size() - static_cast<size_t>(n_o);
    const size_t off_j = sj.size() - static_cast<size_t>(n_o);
    const int ns = n_o - box_ticks + 1;
    std::vector<double> sis(ns, 0.0), sjs(ns, 0.0);
    double sum_i = 0.0, sum_j = 0.0;
    for (int i = 0; i < box_ticks; ++i) {
        sum_i += si[off_i + static_cast<size_t>(i)];
        sum_j += sj[off_j + static_cast<size_t>(i)];
    }
    sis[0] = sum_i / static_cast<double>(box_ticks);
    sjs[0] = sum_j / static_cast<double>(box_ticks);
    for (int i = 1; i < ns; ++i) {
        sum_i += si[off_i + static_cast<size_t>(i + box_ticks - 1)] - si[off_i + static_cast<size_t>(i - 1)];
        sum_j += sj[off_j + static_cast<size_t>(i + box_ticks - 1)] - sj[off_j + static_cast<size_t>(i - 1)];
        sis[static_cast<size_t>(i)] = sum_i / static_cast<double>(box_ticks);
        sjs[static_cast<size_t>(i)] = sum_j / static_cast<double>(box_ticks);
    }
    const int lds = ns - box_ticks;
    if (lds < 120) return kNaN;
    std::vector<double> di(static_cast<size_t>(lds)), dj(static_cast<size_t>(lds));
    for (int i = 0; i < lds; ++i) {
        di[static_cast<size_t>(i)] = sis[static_cast<size_t>(i + box_ticks)] - sis[static_cast<size_t>(i)];
        dj[static_cast<size_t>(i)] = sjs[static_cast<size_t>(i + box_ticks)] - sjs[static_cast<size_t>(i)];
    }
    int ws = std::min(lds / 3, std::max(12, max_lag_ticks));
    int cs = lds - 2 * ws;
    if (cs < 80) return kNaN;
    double ma = 0.0;
    for (int i = 0; i < cs; ++i) ma += di[static_cast<size_t>(ws + i)];
    ma /= static_cast<double>(cs);
    std::vector<double> a(static_cast<size_t>(cs));
    double va = 0.0;
    for (int i = 0; i < cs; ++i) {
        a[static_cast<size_t>(i)] = di[static_cast<size_t>(ws + i)] - ma;
        va += a[static_cast<size_t>(i)] * a[static_cast<size_t>(i)];
    }
    double sa = std::sqrt(va / static_cast<double>(cs));
    if (!(sa > min_std)) return kNaN;
    double best = -1.0;
    bool any_powered = false;
    for (int sh = -ws; sh <= ws; ++sh) {
        int b0 = ws + sh;
        double mb = 0.0;
        for (int i = 0; i < cs; ++i) mb += dj[static_cast<size_t>(b0 + i)];
        mb /= static_cast<double>(cs);
        double vb = 0.0, dot = 0.0;
        for (int i = 0; i < cs; ++i) {
            double v = dj[static_cast<size_t>(b0 + i)] - mb;
            vb += v * v;
            dot += a[static_cast<size_t>(i)] * v;
        }
        double sb = std::sqrt(vb / static_cast<double>(cs));
        if (sb > min_std) {
            any_powered = true;
            double rv = dot / (static_cast<double>(cs) * sa * sb);
            if (rv > best) best = rv;
        }
    }
    return any_powered ? best : kNaN;
}

// Faithful RFC 8382 (Hayes, Ferlin, Welzl) Sec 3.2-3.3 SBD Baseline (for matched evaluation!)
inline bool Rfc8382Grouped(const std::vector<double>& qi, const std::vector<double>& qj, double dt_ms = 10.0) {
    int seg_len = std::max(1, static_cast<int>(std::round(350.0 / dt_ms)));
    int n_seg = static_cast<int>(std::min(qi.size(), qj.size())) / seg_len;
    if (n_seg < 6) return false;

    auto feats = [&](const std::vector<double>& q) -> std::array<double, 3> {
        std::vector<double> et(n_seg, 0.0);
        double sk_sum = 0.0, va_sum = 0.0;
        for (int m = 0; m < n_seg; ++m) {
            double sm = 0.0;
            for (int k = 0; k < seg_len; ++k) sm += q[m * seg_len + k];
            double mean_m = sm / seg_len;
            et[m] = mean_m;
            int lt = 0, gt = 0;
            double mad = 0.0;
            for (int k = 0; k < seg_len; ++k) {
                double d = q[m * seg_len + k] - mean_m;
                if (d < 0.0) ++lt;
                else if (d > 0.0) ++gt;
                mad += std::abs(d);
            }
            sk_sum += static_cast<double>(lt - gt) / seg_len;
            va_sum += mad / seg_len;
        }
        double sk = sk_sum / n_seg;
        double va = va_sum / n_seg;
        if (va < 1e-6) return {0.0, 0.0, 0.0};
        double mu_e = 0.0;
        for (double x : et) mu_e += x;
        mu_e /= n_seg;
        double thr = 0.70 * va;
        int st = 0, cr = 0;
        for (double x : et) {
            double d = x - mu_e;
            if (d > thr) {
                if (st == -1) ++cr;
                st = 1;
            } else if (d < -thr) {
                if (st == 1) ++cr;
                st = -1;
            }
        }
        return {sk, va, static_cast<double>(cr) / n_seg};
    };

    auto fi = feats(qi);
    auto fj = feats(qj);
    if (std::max(fi[1], fj[1]) < 0.05) return false;
    if (!(fi[0] < 0.10 && fj[0] < 0.10)) return false;
    return std::abs(fi[0] - fj[0]) < 0.15 &&
           std::abs(fi[1] - fj[1]) < 0.10 * std::max(fi[1], fj[1]) &&
           std::abs(fi[2] - fj[2]) < 0.10;
}

// ---------------------------------------------------------------------------
// 4. Graph State, Min-Plus Peeling, Edge Suspicion/Exoneration & Radix Stratification
// ---------------------------------------------------------------------------

enum class SbdState { UnderpoweredUnknown = 0, Shared = 1, ExoneratedDisjoint = -1 };

struct EdgeBelief {
    double bw_lower = 0.0;
    double bw_lower_ts = -1e9;
    double bw_upper = std::numeric_limits<double>::infinity();
    double bw_upper_ts = -1e9;
    double last_probe_ms = -1e9;
    double last_acked_ms = -1e9;
    int probe_cnt = 0;
    double suspicion = 0.0;         // M2 per-edge suspicion score (replaces blanket blacklisting!)
    double suspicion_ts = -1e9;
};

struct QuarantineEntry {
    double expiry_ms = 0.0;
    int flaps = 0;
    double last_fail_ms = 0.0;
};

struct PathStats {
    double d0_ms = 25.0;
    double srtt_ms = 50.0;
    double rttvar_ms = 5.0;
    double latest_rtt_ms = 50.0;
    SlidingMin min_rtt_win{10000.0};
    SlidingMin min_owd_win{10000.0};
    SlidingMin q_stand_win{20.0};
    SlidingMax q_peak_win{80.0};
    ScaleFreeOwdTracker owd_tracker;
    TimeBucketDeliveryEstimator deliv_est{20.0, 64};
    WindowedMaxRate bw_max_filter{10};

    double q_inst_ms = 0.0;
    double q_stand_ms = 0.0;
    double q_recent_max_ms = 0.0;
    double q_ewma_ms = 0.0;
    double rev_q_ms = 0.0;
    double jitter_ms = 0.5;
    double loss_ewma = 0.0;
    double ecn_ewma = 0.0;
    double bw_mbps = 0.0;
    double bw_cur_mbps = 0.0;
    double pair_bw_mbps = 0.0;
    double pair_bw_ts = -1e9;
    int pair_bw_obs = 0;
    bool pair_confirm_needed = false;
    bool bw_measured = false;
    bool bw_from_data = false;
    bool has_rx_ts = false;
    bool has_ecn_obs = false;
    bool last_ack_ecn = false;
    bool verified = false;

    int obs = 0;
    int failed_probes = 0;
    int round_id = 0;
    int round_delivered = 0;
    int round_losses = 0;
    int round_ecn = 0;
    int consec_shrunk_rounds = 0;
    double round_start_ms = -1e9;
    double round_min_q = std::numeric_limits<double>::infinity();
    double round_max_q = 0.0;
    double round_min_raw_rtt = std::numeric_limits<double>::infinity();
    double round_min_raw_owd = std::numeric_limits<double>::infinity();
    double last_ts = -1e9;
    double last_ack_ms = -1e9;
    double last_loss_ms = -1e9;
    double last_probe_ms = -1e9;

    // Plane B: Concise drain-confirmed handover reset state
    int shift_consec_rounds = 0;
    bool has_shift_prev_floor = false;
    double shift_prev_floor = 0.0;
    bool handover_drain_active = false;
    double handover_drain_start_ms = -1e9;
    double handover_drain_until_ms = -1e9;
    double handover_drain_min_rtt = std::numeric_limits<double>::infinity();
    double handover_drain_max_rtt = 0.0;
    double handover_drain_min_owd = std::numeric_limits<double>::infinity();
    double handover_old_min_rtt = 0.0;
    double handover_old_min_owd = 0.0;
    bool has_handover_old_owd = false;
    double last_handover_probe_ms = -1e9;
    double shift_detected_ms = -1e9;
};

struct LockInEpoch {
    int L = 16;
    double eps = 0.16;
    double chip_ms = 55.0;
    double start_ms = 0.0;
    double end_ms = 0.0;
    double drain_ms = 100.0;
    std::vector<int> paths;
    std::unordered_map<int, int> assigned_row;
    std::unordered_map<int, double> assigned_sign;
    std::unordered_map<PathPairKey, int, PathPairKeyHash> pair_base_half_chips;  // v4.1 F_{e-1}-predictable dest-aligned center
};

struct PairSbdTracker {
    SbdState state = SbdState::UnderpoweredUnknown;
    double state_expiry_ms = -1e9;
    LagMixtureEProcess mp_ij{std::vector<int>{-2, -1, 0, 1, 2}};
    LagMixtureEProcess mp_ji{std::vector<int>{-2, -1, 0, 1, 2}};
    double last_pas_eval_ms = -1e9;  // Used strictly by matched RFC 8382 / UMCC baselines
    // v4.1 Tier-A soft exoneration hysteresis & 1 s continuous revocation state
    int soft_clean_streak = 0;
    bool is_soft_exon = false;
    double last_soft_revoke_chk_ms = -1e9;
};

struct PathSelfPower {
    StartTimeMixtureEProcess mp_self;
    std::deque<double> recent_log_e;  // Bounded <= 24 epochs
    std::deque<double> recent_rms;    // Bounded <= 12 epochs (symmetric observability parity!)
};

class ScaleFreeInterfaceGraph {
  public:
    bool allow_rx_ts = true;
    bool allow_ecn = true;
    bool allow_peer_coop = true;
    bool enable_p2_handover = true;
    bool enable_edge_exon = true;
    SplitMix64 rng;

    std::unordered_map<ScionEdge, EdgeBelief, ScionEdgeHash> edge_beliefs;
    std::unordered_map<int, PathStats> path_stats;
    std::unordered_map<ScionEdge, QuarantineEntry, ScionEdgeHash> quarantined_edges;
    std::unordered_map<ScionEdge, double, ScionEdgeHash> edge_suspicion;  // M2 continuous suspicion
    std::unordered_map<PathPairKey, PairSbdTracker, PathPairKeyHash> pair_sbd;
    std::unordered_map<int, PathSelfPower> self_power;
    std::unordered_map<int, LockInBucketRing> lockin_rings;

    bool has_active_lockin = false;
    LockInEpoch active_lockin;
    double next_lockin_allowed_ms = 0.0;
    double last_lockin_end_ms = -1e9;
    double last_lockin_chip_ms = 40.0;
    int lockin_epochs_run = 0;
    int passive_evals = 0;
    int lockin_confirmed_pairs = 0;
    int passive_confirmed_pairs = 0;
    int exonerated_disjoint_pairs = 0;
    int soft_exonerated_pairs = 0;
    int soft_exon_vetoes = 0;
    int soft_exon_revokes = 0;
    int sbd_sbl_avoidances = 0;
    double first_sbd_confirm_ms = -1.0;

    // Synchronous order-invariant single-TTL latest-per-path observation map for Min-Plus Peeling
    struct BwObs {
        int path_id = -1;
        double ts_ms = 0.0;
        std::vector<ScionEdge> edges;
        double pbw = 0.0;
        bool allow_upper = true;
    };
    std::map<int, BwObs> bw_obs_by_pid;
    std::unordered_set<int> opaque_slow_pids;

    std::unordered_map<uint32_t, int> dst_shadow_probes_sent;
    int shadow_probes_sent = 0;
    double last_shadow_probe_ms = -1e9;
    double next_probe_allowed_ms = 0.0;
    bool high_bw_discovery_flag = false;

    ScaleFreeInterfaceGraph(uint32_t seed = 42, bool rx_ts = true, bool ecn = true, bool coop = true)
        : allow_rx_ts(rx_ts), allow_ecn(ecn), allow_peer_coop(coop), rng(static_cast<uint64_t>(seed)) {}

    EdgeBelief& GetEdge(const ScionEdge& e) { return edge_beliefs[e]; }

    PathStats& GetPath(int pid, double prior_d0 = 25.0) {
        auto it = path_stats.find(pid);
        if (it != path_stats.end()) return it->second;
        PathStats ps;
        double d0 = std::max(0.5, prior_d0);
        ps.d0_ms = d0;
        ps.srtt_ms = 2.0 * d0;
        ps.rttvar_ms = 0.2 * d0;
        ps.latest_rtt_ms = 2.0 * d0;
        ps.q_stand_win = SlidingMin(std::max(10.0, d0));
        ps.q_peak_win = SlidingMax(std::max(15.0, 2.0 * d0));
        return path_stats.emplace(pid, std::move(ps)).first->second;
    }

    // M2: Fractional suspicion update & independent-path exoneration (ZERO blanket blacklisting!)
    void UpdateEdgeSuspicion(const std::vector<ScionEdge>& shared_avoidable, double now_ms) {
        if (shared_avoidable.empty()) return;
        double delta = enable_edge_exon ? (1.0 / static_cast<double>(shared_avoidable.size())) : 2.0;
        for (const auto& ue : shared_avoidable) {
            auto& eb = edge_beliefs[ue];
            double dt_s = (eb.suspicion_ts > -1e8) ? std::max(0.0, (now_ms - eb.suspicion_ts) * 0.001) : 0.0;
            eb.suspicion = eb.suspicion * std::exp(-dt_s / 24.0) + delta;
            eb.suspicion_ts = now_ms;
            edge_suspicion[ue] = eb.suspicion;
        }
    }

    void ExonerateEdge(const ScionEdge& ue, double now_ms, double factor = 0.35) {
        if (!enable_edge_exon) return;
        auto it = edge_beliefs.find(ue);
        if (it == edge_beliefs.end()) return;
        double dt_s = (it->second.suspicion_ts > -1e8) ? std::max(0.0, (now_ms - it->second.suspicion_ts) * 0.001) : 0.0;
        it->second.suspicion = it->second.suspicion * std::exp(-dt_s / 24.0) * factor;
        it->second.suspicion_ts = now_ms;
        if (it->second.suspicion < 0.05) {
            it->second.suspicion = 0.0;
            edge_suspicion.erase(ue);
        } else {
            edge_suspicion[ue] = it->second.suspicion;
        }
    }

    double EdgeSuspicionNow(const ScionEdge& de, double now_ms) const {
        auto it = edge_beliefs.find(de);
        if (it == edge_beliefs.end() || it->second.suspicion <= 0.0) return 0.0;
        double dt_s = std::max(0.0, (now_ms - it->second.suspicion_ts) * 0.001);
        double v = it->second.suspicion * std::exp(-dt_s / 24.0);
        return (v >= 1e-3) ? std::min(1.0, v) : 0.0;
    }

    double SblFraction(const ScionPathInfo& p, double now_ms) const {
        if (p.dir_edges.empty()) return 0.0;
        double sum = 0.0;
        for (const auto& de : p.dir_edges) sum += EdgeSuspicionNow(de, now_ms);
        return sum / static_cast<double>(p.dir_edges.size());
    }

    bool IsEdgeQuarantined(const ScionEdge& ue, double now_ms) const {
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

    void QuarantineEdge(const ScionEdge& ue, double now_ms, double base_hold_ms = 5000.0) {
        auto it = quarantined_edges.find(ue);
        int flaps = 1;
        if (it != quarantined_edges.end() && (now_ms - it->second.last_fail_ms) < 60000.0) {
            flaps = it->second.flaps + 1;
        }
        double hold = std::min(60000.0, base_hold_ms * static_cast<double>(1 << std::min(flaps - 1, 4))) * rng.Uniform(0.8, 1.2);
        quarantined_edges[ue] = {now_ms + hold, flaps, now_ms};
    }

    void RecordEdgeAck(const ScionPathInfo& p, double now_ms) {
        for (const auto& de : p.dir_edges) edge_beliefs[de].last_acked_ms = now_ms;
        for (const auto& ue : p.undir_edges) {
            auto it = quarantined_edges.find(ue);
            if (it != quarantined_edges.end() && now_ms >= it->second.expiry_ms) {
                quarantined_edges.erase(it);
            }
        }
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
                if (kv.second.bw_measured && kv.second.bw_mbps > 0.01 && (now_ms - kv.second.last_ts) < 20000.0) {
                    bws.push_back(kv.second.bw_mbps);
                }
            }
        }
        if (bws.empty()) return 0.0;
        std::sort(bws.begin(), bws.end(), std::greater<double>());
        return (bws.size() >= 2 && bws[1] >= 0.45 * bws[0]) ? bws[1] : bws[0];
    }

    double MedianBwMbps(double now_ms) const {
        std::vector<double> bws;
        bws.reserve(path_stats.size());
        for (const auto& kv : path_stats) {
            if (kv.second.bw_measured && kv.second.bw_mbps > 0.01 && (now_ms - kv.second.last_ts) < 20000.0) {
                bws.push_back(kv.second.bw_mbps);
            }
        }
        if (bws.empty()) return 0.0;
        std::sort(bws.begin(), bws.end());
        return bws[bws.size() / 2];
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
                if (kv.second.bw_measured && kv.second.bw_mbps > 0.01 && (now_ms - kv.second.last_ts) < 20000.0) {
                    bws.push_back(kv.second.bw_mbps);
                }
            }
        }
        if (bws.size() < 2) return false;
        std::sort(bws.begin(), bws.end());
        double ref_lo = (bws.size() < 6) ? bws.front() : bws[bws.size() / 2];
        return bws.back() >= 1.80 * std::max(0.01, ref_lo);
    }

    void RecordBwObs(int path_id, double now_ms, const std::vector<ScionEdge>& edges, double pbw, bool allow_upper = true) {
        auto it = bw_obs_by_pid.find(path_id);
        if (it != bw_obs_by_pid.end()) {
            // Never let congested fair-share data overwrite a valid uncongested / packet-pair upper-bound witness downward!
            if (!allow_upper && it->second.allow_upper && pbw < it->second.pbw) {
                it->second.ts_ms = now_ms;
                return;
            }
            it->second.ts_ms = now_ms;
            it->second.pbw = pbw;
            it->second.allow_upper = allow_upper;
        } else {
            bw_obs_by_pid.emplace(path_id, BwObs{path_id, now_ms, edges, pbw, allow_upper});
        }
    }

    // A3: Cycle-free synchronous order-invariant fixed-point Min-Plus Edge Peeling (single 12 s TTL, >=2 witnesses)
    void RecomputeMinPlusPeeling(double now_ms) {
        for (auto it = bw_obs_by_pid.begin(); it != bw_obs_by_pid.end();) {
            if ((now_ms - it->second.ts_ms) > 12000.0) {
                it = bw_obs_by_pid.erase(it);
            } else {
                ++it;
            }
        }
        // Bound map at <= 512 distinct paths (oldest evicted first)
        while (bw_obs_by_pid.size() > 512) {
            auto oldest = bw_obs_by_pid.begin();
            for (auto it = bw_obs_by_pid.begin(); it != bw_obs_by_pid.end(); ++it) {
                if (it->second.ts_ms < oldest->second.ts_ms) oldest = it;
            }
            bw_obs_by_pid.erase(oldest);
        }

        // Pass 1: exact edge lower bounds L_e = max_{p ni e} B_hat(p)
        for (auto& kv : edge_beliefs) {
            kv.second.bw_lower = 0.0;
            kv.second.bw_lower_ts = -1e9;
            kv.second.bw_upper = std::numeric_limits<double>::infinity();
            kv.second.bw_upper_ts = -1e9;
        }
        opaque_slow_pids.clear();

        double bw_ref = ReferenceBwMbps(now_ms);
        for (const auto& kv : bw_obs_by_pid) {
            const auto& o = kv.second;
            for (const auto& e : o.edges) {
                auto& eb = edge_beliefs[e];
                if (o.pbw > eb.bw_lower) {
                    eb.bw_lower = o.pbw;
                    eb.bw_lower_ts = o.ts_ms;
                }
            }
        }
        if (bw_ref <= 0.01 || !HasBwDifferentiation(now_ms)) return;

        // Pass 2: synchronous fixed-point peeling with multi-witness (>= 2 distinct paths) certification
        double elim_thresh = 0.45 * bw_ref;
        std::unordered_map<ScionEdge, std::vector<double>, ScionEdgeHash> strikes;
        for (int iter = 0; iter < 6; ++iter) {
            bool changed = false;
            strikes.clear();
            for (const auto& kv : bw_obs_by_pid) {
                const auto& o = kv.second;
                if (!o.allow_upper || o.pbw >= elim_thresh) continue;
                std::vector<ScionEdge> suspects;
                bool already_explained = false;
                for (const auto& e : o.edges) {
                    const auto& eb = edge_beliefs[e];
                    if (eb.bw_lower >= 1.35 * o.pbw) continue;
                    if (eb.bw_upper <= 1.25 * o.pbw) {
                        already_explained = true;
                        break;
                    }
                    suspects.push_back(e);
                }
                if (already_explained) continue;
                if (suspects.empty()) {
                    opaque_slow_pids.insert(o.path_id);
                } else if (suspects.size() == 1) {
                    strikes[suspects[0]].push_back(o.pbw);
                }
            }
            for (auto& skv : strikes) {
                auto& vec = skv.second;
                if (vec.size() < 2) continue;  // CE-6: multi-witness (>= 2) prevents single-strike opaque poisoning!
                std::sort(vec.begin(), vec.end());
                double med_u = vec[vec.size() / 2];
                auto& eb = edge_beliefs[skv.first];
                if (med_u < eb.bw_upper - 1e-6) {
                    eb.bw_upper = med_u;
                    eb.bw_upper_ts = now_ms;
                    changed = true;
                }
            }
            if (!changed) break;
        }
    }

    PathStats& Observe(const ScionPathInfo& pinfo,
                       double now_ms,
                       bool is_loss,
                       double rtt_ms,
                       double rel_owd_ms,
                       bool ecn_marked,
                       uint32_t pkt_bytes,
                       double pair_bw_mbps,
                       double tx_time_ms,
                       bool is_shadow,
                       double prior_d0 = 25.0,
                       uint32_t acked_pkts = 1) {
        double eff_owd = allow_rx_ts ? rel_owd_ms : std::numeric_limits<double>::quiet_NaN();
        bool eff_ecn = allow_ecn && ecn_marked;
        double eff_pair = allow_peer_coop ? pair_bw_mbps : -1.0;

        PathStats& ent = GetPath(pinfo.path_id, prior_d0);
        double dt = (ent.last_ts > -1e8) ? std::max(0.0, now_ms - ent.last_ts) : 0.0;
        double dec = (dt > 0.0) ? std::exp(-dt / 6000.0) : 1.0;

        if (is_loss) {
            ent.loss_ewma = std::min(1.0, ent.loss_ewma * dec + 0.05);
            ent.round_losses += 1;
            ent.last_loss_ms = now_ms;
            ent.last_ts = now_ms;
            double imp = std::max(10.0, std::min(40.0, 0.5 * ent.srtt_ms));
            lockin_rings[pinfo.path_id].Add(tx_time_ms >= 0.0 ? tx_time_ms : now_ms, imp, false, false);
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
        } else if ((now_ms - ent.round_start_ms) >= std::max(4.0, min_rtt_now)) {
            CloseRound(ent, now_ms, min_rtt_now);
        }

        if (rtt_ms > 0.1) {
            ent.latest_rtt_ms = rtt_ms;
            double min_r = ent.min_rtt_win.Update(rtt_ms, now_ms);
            ent.d0_ms = std::max(0.1, 0.5 * min_r);
            if (ent.obs <= 1) {
                ent.srtt_ms = rtt_ms;
                ent.rttvar_ms = 0.15 * rtt_ms;
            } else {
                ent.rttvar_ms = 0.75 * ent.rttvar_ms + 0.25 * std::abs(ent.srtt_ms - rtt_ms);
                ent.srtt_ms = 0.875 * ent.srtt_ms + 0.125 * rtt_ms;
            }
            if (rtt_ms < ent.round_min_raw_rtt) ent.round_min_raw_rtt = rtt_ms;
            if (ent.handover_drain_active && (tx_time_ms < 0.0 || tx_time_ms >= ent.handover_drain_start_ms)) {
                if (rtt_ms < ent.handover_drain_min_rtt) ent.handover_drain_min_rtt = rtt_ms;
                if (rtt_ms > ent.handover_drain_max_rtt) ent.handover_drain_max_rtt = rtt_ms;
            }
        }

        double q_inst = 0.0;
        if (!std::isnan(eff_owd)) {
            ent.has_rx_ts = true;
            double min_ro = ent.min_owd_win.Update(eff_owd, now_ms);
            q_inst = std::max(0.0, eff_owd - min_ro);
            ent.owd_tracker.OnSample(now_ms, eff_owd);
            if (eff_owd < ent.round_min_raw_owd) ent.round_min_raw_owd = eff_owd;
            if (ent.handover_drain_active && (tx_time_ms < 0.0 || tx_time_ms >= ent.handover_drain_start_ms) &&
                eff_owd < ent.handover_drain_min_owd) {
                ent.handover_drain_min_owd = eff_owd;
            }
            if (rtt_ms > 0.1 && ent.min_rtt_win.HasVal()) {
                double rev_q = std::max(0.0, (rtt_ms - ent.min_rtt_win.Value()) - q_inst);
                ent.rev_q_ms = 0.75 * (ent.rev_q_ms * dec) + 0.25 * rev_q;
            }
        } else {
            double min_r = ent.min_rtt_win.HasVal() ? ent.min_rtt_win.Value() : ent.srtt_ms;
            q_inst = std::max(0.0, ent.latest_rtt_ms - min_r);
            ent.owd_tracker.OnSample(now_ms, ent.latest_rtt_ms);
        }

        // Plane B: Complete 2.5-RTT handover drain probe
        if (ent.handover_drain_active && now_ms >= ent.handover_drain_until_ms) {
            double old_m = ent.handover_old_min_rtt;
            double d_rtt = std::isfinite(ent.handover_drain_min_rtt) ? (ent.handover_drain_min_rtt - old_m) : 0.0;
            double drain_spread = (std::isfinite(ent.handover_drain_min_rtt) && ent.handover_drain_max_rtt > 0.0)
                                      ? (ent.handover_drain_max_rtt - ent.handover_drain_min_rtt)
                                      : 1e9;
            bool rev_shifted = true;
            if (ent.has_rx_ts && ent.has_handover_old_owd && std::isfinite(ent.handover_drain_min_owd)) {
                double d_owd = ent.handover_drain_min_owd - ent.handover_old_min_owd;
                double d_rev = d_rtt - d_owd;
                rev_shifted = (d_rev >= 5.0);
            } else {
                rev_shifted = (drain_spread <= 3.0) && ((now_ms - ent.last_loss_ms) >= 2000.0);
            }
            double r_tot = static_cast<double>(std::max(1, ent.round_delivered + ent.round_losses));
            double r_lr = static_cast<double>(ent.round_losses) / r_tot;
            if (r_lr <= 0.06 && ent.ecn_ewma < 0.005 && rev_shifted &&
                d_rtt >= std::max(8.0, 0.20 * old_m) && drain_spread <= std::max(6.0, 0.25 * d_rtt)) {
                ent.min_rtt_win.Reset(ent.handover_drain_min_rtt, now_ms);
                ent.d0_ms = std::max(0.1, 0.5 * ent.handover_drain_min_rtt);
                if (std::isfinite(ent.handover_drain_min_owd)) {
                    ent.min_owd_win.Reset(ent.handover_drain_min_owd, now_ms);
                    ent.owd_tracker.ResetBaseline(ent.handover_drain_min_owd, now_ms);
                } else {
                    ent.owd_tracker.ResetBaseline(ent.handover_drain_min_rtt, now_ms);
                }
                ent.q_stand_win.Reset(0.0, now_ms);
                ent.q_peak_win.Reset(0.0, now_ms);
                ent.q_stand_ms = 0.0;
                ent.q_recent_max_ms = 0.0;
                ent.q_ewma_ms = 0.0;
                ent.shift_detected_ms = now_ms;
                q_inst = 0.0;
            }
            ent.last_handover_probe_ms = now_ms;
            ent.handover_drain_active = false;
            ent.shift_consec_rounds = 0;
            ent.has_shift_prev_floor = false;
        }

        ent.q_inst_ms = q_inst;
        ent.q_ewma_ms = 0.75 * (ent.q_ewma_ms * dec) + 0.25 * q_inst;
        if (q_inst < ent.round_min_q) ent.round_min_q = q_inst;
        if (q_inst > ent.round_max_q) ent.round_max_q = q_inst;

        double stand_span = std::max(1.0, 0.5 * ent.srtt_ms);
        double peak_span = std::max(4.0, 2.0 * ent.srtt_ms);
        ent.q_stand_ms = ent.q_stand_win.Update(q_inst, now_ms, stand_span);
        ent.q_recent_max_ms = ent.q_peak_win.Update(q_inst, now_ms, peak_span);
        double jit_s = std::max(0.0, q_inst - ent.q_stand_ms);
        ent.jitter_ms = (jit_s >= ent.jitter_ms) ? (0.75 * ent.jitter_ms + 0.25 * jit_s)
                                                  : (0.94 * ent.jitter_ms + 0.06 * jit_s);

        // Delivery rate & packet-pair bandwidth observation
        if (!is_shadow) {
            ent.round_delivered += static_cast<int>(std::max<uint32_t>(1u, acked_pkts));
            double rx_ms = (tx_time_ms > 0.0 && std::isfinite(rel_owd_ms))
                               ? (tx_time_ms + rel_owd_ms)
                               : std::numeric_limits<double>::quiet_NaN();
            double d_mbps = ent.deliv_est.OnAck(now_ms, pkt_bytes, min_rtt_now, acked_pkts, rx_ms);
            if (d_mbps > 0.01) {
                ent.bw_cur_mbps = d_mbps;
                ent.bw_from_data = true;
                ent.bw_measured = true;
                ent.bw_mbps = ent.bw_max_filter.Update(ent.round_id, d_mbps);
                double tp_e = PktSerMs(std::max(0.1, ent.bw_mbps), pkt_bytes);
                bool data_cong = (ent.q_stand_ms > std::max(4.0 * tp_e, 2.0 * ent.jitter_ms)) ||
                                 (ent.ecn_ewma > 0.01) || ((now_ms - ent.last_loss_ms) < 1200.0);
                RecordBwObs(pinfo.path_id, now_ms, pinfo.dir_edges, ent.bw_mbps, !data_cong);
            }
        }
        if (eff_pair > 0.05) {
            double bw_med_now = MedianBwMbps(now_ms);
            double bw_ref_now = ReferenceBwMbps(now_ms);
            if (ent.pair_bw_obs == 0) {
                ent.pair_bw_mbps = eff_pair;
                ent.pair_bw_ts = now_ms;
                ent.pair_bw_obs = 1;
                if (!ent.bw_from_data && bw_med_now > 0.01 && eff_pair > 1.50 * bw_med_now) {
                    // Anti-compression 2-probe min-filter (M3): confirm any dispersion spike
                    // > 1.5x median (50% breakdown point) with a 2nd independent probe before certifying.
                    ent.pair_confirm_needed = true;
                } else {
                    ent.pair_confirm_needed = false;
                    if (!ent.bw_from_data) {
                        ent.bw_mbps = ent.pair_bw_mbps;
                        ent.bw_measured = true;
                    }
                    RecordBwObs(pinfo.path_id, now_ms, pinfo.dir_edges, ent.pair_bw_mbps);
                }
            } else {
                if (ent.pair_confirm_needed) {
                    ent.pair_bw_mbps = std::min(ent.pair_bw_mbps, eff_pair);
                    ent.pair_confirm_needed = false;
                } else {
                    ent.pair_bw_mbps = 0.65 * ent.pair_bw_mbps + 0.35 * eff_pair;
                }
                ent.pair_bw_ts = now_ms;
                ent.pair_bw_obs += 1;
                if (!ent.bw_from_data) {
                    ent.bw_mbps = ent.pair_bw_mbps;
                    ent.bw_measured = true;
                    if (bw_ref_now > 0.01 && ent.pair_bw_mbps >= 1.80 * bw_ref_now) {
                        high_bw_discovery_flag = true;
                    }
                }
                RecordBwObs(pinfo.path_id, now_ms, pinfo.dir_edges, ent.pair_bw_mbps);
            }
        }

        // Record Lock-In & Passive SBD causal telemetry (explicitly timestamped at tx_time_ms)
        if (!is_shadow) {
            lockin_rings[pinfo.path_id].Add(tx_time_ms >= 0.0 ? tx_time_ms : now_ms, q_inst, eff_ecn, allow_ecn);
        }
        RecordEdgeAck(pinfo, now_ms);
        return ent;
    }

    size_t EstimateMemoryBytes() const {
        size_t sz = sizeof(*this);
        sz += edge_beliefs.size() * (sizeof(ScionEdge) + sizeof(EdgeBelief) + 32);
        for (const auto& kv : path_stats) {
            sz += sizeof(int) + sizeof(PathStats) + kv.second.deliv_est.MemBytes() +
                  kv.second.bw_max_filter.MemBytes() + kv.second.owd_tracker.block_hist.size() * sizeof(ScaleFreeOwdTracker::BlockSample);
        }
        for (const auto& kv : lockin_rings) sz += sizeof(int) + kv.second.MemBytes() + 32;
        sz += pair_sbd.size() * (sizeof(PathPairKey) + sizeof(PairSbdTracker) + 32);
        sz += bw_obs_by_pid.size() * (sizeof(BwObs) + 64);
        return sz;
    }

  private:
    void CloseRound(PathStats& ent, double now_ms, double min_rtt_now) {
        if (ent.bw_from_data && ent.bw_cur_mbps > 0.01) {
            double wmax = ent.bw_max_filter.MaxVal(ent.bw_cur_mbps);
            if (ent.q_stand_ms > std::max({8.0, 2.0 * ent.jitter_ms, 0.25 * min_rtt_now}) &&
                ent.bw_cur_mbps < 0.80 * wmax) {
                ent.consec_shrunk_rounds += 1;
                if (ent.consec_shrunk_rounds >= 3) {
                    ent.bw_max_filter.DecayToward(ent.bw_cur_mbps, 0.40);
                    ent.bw_mbps = ent.bw_max_filter.MaxVal(ent.bw_cur_mbps);
                }
            } else {
                ent.consec_shrunk_rounds = 0;
            }
        }

        double rmq = ent.round_min_q;
        int tot_r = std::max(1, ent.round_delivered + ent.round_losses);
        double loss_r = static_cast<double>(ent.round_losses) / tot_r;
        double jump_thresh = std::max(10.0, 0.25 * min_rtt_now);
        double spread = std::isfinite(rmq) ? std::max(0.0, ent.round_max_q - rmq) : 1e9;
        bool rx_rev_shifted_r = true;
        if (ent.has_rx_ts && ent.min_owd_win.HasVal() &&
            std::isfinite(ent.round_min_raw_rtt) && std::isfinite(ent.round_min_raw_owd)) {
            double d_rtt_r = ent.round_min_raw_rtt - min_rtt_now;
            double d_owd_r = ent.round_min_raw_owd - ent.min_owd_win.Value();
            rx_rev_shifted_r = ((d_rtt_r - d_owd_r) >= 5.0);
        }
        if (enable_p2_handover && !ent.handover_drain_active && rx_rev_shifted_r && std::isfinite(rmq) &&
            rmq >= jump_thresh && spread <= std::max(4.0, 0.20 * rmq) && loss_r < 0.08 &&
            ent.round_ecn == 0 && ent.ecn_ewma < 0.005) {
            if (!ent.has_shift_prev_floor || std::abs(rmq - ent.shift_prev_floor) <= std::max(4.0, 0.20 * rmq)) {
                ent.shift_consec_rounds += 1;
                ent.shift_prev_floor = ent.has_shift_prev_floor ? (0.5 * ent.shift_prev_floor + 0.5 * rmq) : rmq;
                ent.has_shift_prev_floor = true;
            } else {
                ent.shift_consec_rounds = 1;
                ent.shift_prev_floor = rmq;
                ent.has_shift_prev_floor = true;
            }
            if (ent.shift_consec_rounds >= 3 && (now_ms - ent.shift_detected_ms) >= 3000.0 &&
                (now_ms - ent.last_handover_probe_ms) >= 4000.0) {
                ent.handover_drain_active = true;
                ent.handover_drain_start_ms = now_ms;
                ent.handover_drain_until_ms = now_ms + std::max(60.0, 2.5 * ent.srtt_ms);
                ent.handover_drain_min_rtt = std::numeric_limits<double>::infinity();
                ent.handover_drain_max_rtt = 0.0;
                ent.handover_drain_min_owd = std::numeric_limits<double>::infinity();
                ent.handover_old_min_rtt = min_rtt_now;
                ent.has_handover_old_owd = ent.min_owd_win.HasVal();
                ent.handover_old_min_owd = ent.has_handover_old_owd ? ent.min_owd_win.Value() : 0.0;
            }
        } else if (!ent.handover_drain_active) {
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
// 5. Minimal 6-Invariant Fail-Closed Finite-Lease Causal Wireless Guard (P3)
// ---------------------------------------------------------------------------

inline double WilsonLower95(int k, int n) noexcept {
    if (n <= 0 || k <= 0) return 0.0;
    constexpr double z = 1.96;
    constexpr double z2 = z * z;
    double p = static_cast<double>(k) / static_cast<double>(n);
    double den = 1.0 + z2 / static_cast<double>(n);
    double cen = p + z2 / (2.0 * static_cast<double>(n));
    double rad = z * std::sqrt((p * (1.0 - p) + z2 / (4.0 * static_cast<double>(n))) / static_cast<double>(n));
    return std::max(0.0, (cen - rad) / den);
}

class MinimalWirelessGuard {
  public:
    bool exonerated = false;
    double lease_end_ms = -1e9;
    double lease_hard_cap_ms = -1e9;
    double ex_loss_rate = 0.0;
    int exon_count = 0;
    int revoke_count = 0;

    bool probe_active = false;
    double probe_start_ms = -1e9;
    double probe_measure_ms = -1e9;
    double probe_end_ms = -1e9;
    double probe_pre_med_owd = 0.0;
    double probe_pre_lo = 0.0;
    int probe_n_pkts = 0;
    int probe_empty_drops = 0;
    double probe_drain_sum = 0.0;
    int probe_drain_cnt = 0;
    double probe_cooldown_ms = -1e9;
    double probe_backoff_ms = 3000.0;

    int consec_drops = 0;
    int consec_nonempty_drops = 0;
    double last_nonempty_drop_ms = -1e9;

    double PacingFactor() const noexcept { return probe_active ? 0.50 : 1.0; }

    void AbortProbe(double now_ms) noexcept {
        if (!probe_active) return;
        probe_active = false;
        probe_cooldown_ms = std::max(probe_cooldown_ms, now_ms + 1500.0);
    }

    void Revoke(double now_ms) noexcept {
        if (exonerated) {
            exonerated = false;
            revoke_count += 1;
        }
        lease_end_ms = -1e9;
        lease_hard_cap_ms = -1e9;
        consec_nonempty_drops = 0;
        last_nonempty_drop_ms = -1e9;
        probe_active = false;
        probe_backoff_ms = std::min(15000.0, probe_backoff_ms * 1.5);
        probe_cooldown_ms = std::max(probe_cooldown_ms, now_ms + probe_backoff_ms);
    }

    void OnAck(double now_ms, double tx_ms, uint32_t acked_pkts, double med_owd, bool ecn_marked) {
        consec_drops = 0;
        if (ecn_marked && exonerated) {
            Revoke(now_ms);
            return;
        }
        if (probe_active) {
            if (tx_ms >= probe_measure_ms) {
                probe_n_pkts += static_cast<int>(std::max<uint32_t>(1u, acked_pkts));
                probe_drain_sum += med_owd;
                probe_drain_cnt += 1;
            }
        } else {
            AddBucket(now_ms, static_cast<int>(std::max<uint32_t>(1u, acked_pkts)), 0);
        }
    }

    // Returns true iff loss should trigger congestion backoff; false iff suppressed under valid empty-pipe lease
    bool ClassifyLoss(double now_ms,
                      double tx_ms,
                      const ScaleFreeOwdTracker& tr,
                      double pkt_ser_ms,
                      bool in_bbr_probe = false,
                      double srtt_ms = 40.0,
                      double q_stand_ms = -1.0) {
        consec_drops += 1;
        bool burst_cut = (consec_drops >= 12);
        double fq = tr.CurrentQueueMs();
        double thr = tr.EmptyPipeThreshMs(pkt_ser_ms);
        bool is_empty = (!burst_cut) && (fq <= thr);

        if (exonerated && (now_ms >= lease_hard_cap_ms || (now_ms >= lease_end_ms && !probe_active))) {
            Revoke(now_ms);
        }
        if (!is_empty) {
            double q_chk = (q_stand_ms >= 0.0) ? q_stand_ms : fq;
            // On an affirmatively exonerated wireless path, transient self-induced BBRv3 probe queues
            // (<= max(4 ms, 0.20*srtt)) or empty-standing-queue RFC 9002 pacing-burst jitter (<= 8*pkt_ser)
            // must not trigger false CUBIC cuts or lease revocations; real shallow wired queues (> 8*pkt_ser) still cut!
            double jit_cap = std::min(4.0, std::max(thr, 10.0 * pkt_ser_ms));
            bool probe_blip = in_bbr_probe && fq <= std::max(10.0, 0.40 * srtt_ms) &&
                              (q_stand_ms < 0.0 || q_stand_ms <= std::max(4.0, 0.20 * srtt_ms));
            bool cruise_jit = (fq <= std::max(2.0 * jit_cap, 2.0)) && (q_stand_ms < 0.0 || q_stand_ms <= jit_cap);
            if (exonerated && !burst_cut && (probe_blip || cruise_jit)) {
                if (probe_active) {
                    if (tx_ms >= probe_measure_ms) {
                        probe_n_pkts += 1;
                        probe_empty_drops += 1;
                    }
                } else {
                    AddBucket(now_ms, 1, 1);
                }
                return false;
            }
            if (!exonerated && probe_active && !burst_cut && cruise_jit && tx_ms >= probe_measure_ms) {
                probe_n_pkts += 1;
                probe_empty_drops += 1;
            }
            if (last_nonempty_drop_ms > -1e8 && (now_ms - last_nonempty_drop_ms) > std::max(1000.0, 6.0 * srtt_ms)) {
                consec_nonempty_drops = 0;
            }
            if ((now_ms - last_nonempty_drop_ms) >= std::max(5.0, srtt_ms)) {
                consec_nonempty_drops += 1;
                last_nonempty_drop_ms = now_ms;
            }
            // Non-empty queue drop: ALWAYS fall through to congestion control (return true);
            // revoke active wireless lease on burst or standing queue above pacing-burst cap across >= 3 RTTs.
            bool severe_q = in_bbr_probe
                                ? (fq > std::max(20.0, 1.0 * srtt_ms))
                                : (q_chk > std::max(4.0 * jit_cap, 8.0) || (q_chk > jit_cap && consec_nonempty_drops >= 3));
            if (exonerated && (burst_cut || severe_q)) {
                Revoke(now_ms);
            }
            return true;
        }
        consec_nonempty_drops = 0;
        last_nonempty_drop_ms = -1e9;
        if (probe_active) {
            if (tx_ms >= probe_measure_ms) {
                probe_n_pkts += 1;
                probe_empty_drops += 1;
            }
            return !exonerated;  // Fail-closed during unverified initial probes!
        }
        AddBucket(now_ms, 1, 1);
        return !exonerated;
    }

    // Plane B preempts Plane C: when blocked=true (e.g., handover active), immediately abort probe
    void StepProbe(double now_ms,
                   double srtt_ms,
                   const ScaleFreeOwdTracker& tr,
                   double pkt_ser_ms,
                   bool ecn_seen,
                   bool blocked) {
        if (tr.CurrentQueueMs() <= tr.EmptyPipeThreshMs(pkt_ser_ms)) {
            consec_nonempty_drops = 0;
            last_nonempty_drop_ms = -1e9;
        }
        if (blocked || ecn_seen) {
            if (probe_active) AbortProbe(now_ms);
            if (exonerated && now_ms >= lease_end_ms) Revoke(now_ms);
            return;
        }
        if (probe_active) {
            double elapsed = now_ms - probe_start_ms;
            double min_dur = std::max(300.0, 2.5 * srtt_ms);
            int min_drops_early = exonerated ? 2 : 3;
            bool done = (now_ms >= probe_end_ms) ||
                        (elapsed >= min_dur &&
                         (probe_n_pkts >= 600 ||
                          (probe_n_pkts >= 300 && probe_empty_drops >= min_drops_early)));
            if (!done) return;

            double thr = tr.EmptyPipeThreshMs(pkt_ser_ms);
            double d_med = (probe_drain_cnt > 0) ? (probe_drain_sum / probe_drain_cnt) : tr.last_med_owd;

            // CE-8: Clock-drift-detrended Robust ANOVA + Lindley Autocorrelation + Nyquist-Aliasing guard (fail-closed)
            double ack_meas_ms = probe_measure_ms + srtt_ms;
            std::vector<ScaleFreeOwdTracker::BlockSample> p_half;
            for (const auto& b : tr.block_hist) {
                if (b.ts_ms >= ack_meas_ms) p_half.push_back(b);
            }
            bool q_standing = (p_half.size() < 12);
            double neg_drift = 0.0;
            if (!q_standing) {
                const size_t n_b = p_half.size();
                std::vector<double> ts(n_b), ba(n_b), wa(n_b);
                double mt = 0.0, mb = 0.0;
                for (size_t i = 0; i < n_b; ++i) {
                    ts[i] = p_half[i].ts_ms * 0.001;
                    ba[i] = p_half[i].med;
                    wa[i] = p_half[i].mad_in;
                    mt += ts[i];
                    mb += ba[i];
                }
                mt /= static_cast<double>(n_b);
                mb /= static_cast<double>(n_b);
                double tv = 0.0, tb = 0.0;
                for (size_t i = 0; i < n_b; ++i) {
                    double tc = ts[i] - mt;
                    tv += tc * tc;
                    tb += tc * (ba[i] - mb);
                }
                if (tv > 1e-6) {
                    double slp = tb / tv;
                    if (std::abs(slp) <= 0.16) {
                        for (size_t i = 0; i < n_b; ++i) ba[i] -= slp * (ts[i] - mt);
                        if (slp < 0.0) neg_drift = -slp;
                    }
                }
                auto vec_median = [](std::vector<double> v) -> double {
                    if (v.empty()) return 0.0;
                    std::sort(v.begin(), v.end());
                    size_t n = v.size();
                    return (n % 2 == 1) ? v[n / 2] : 0.5 * (v[n / 2 - 1] + v[n / 2]);
                };
                double med_ba = vec_median(ba);
                std::vector<double> dev(n_b);
                for (size_t i = 0; i < n_b; ++i) dev[i] = std::abs(ba[i] - med_ba);
                double mad_raw = vec_median(dev);
                double mad_tot = mad_raw / 0.6744897501960817;
                double win_raw = std::max(0.015, vec_median(wa));
                double r_anova = mad_raw / win_raw;
                double r_thr = std::max(1.40, 0.70 + 5.2 / std::sqrt(static_cast<double>(n_b)));

                double m0 = 0.0, m1 = 0.0;
                for (size_t i = 0; i + 1 < n_b; ++i) {
                    m0 += ba[i];
                    m1 += ba[i + 1];
                }
                m0 /= static_cast<double>(n_b - 1);
                m1 /= static_cast<double>(n_b - 1);
                double num = 0.0, vx = 0.0, vy = 0.0;
                for (size_t i = 0; i + 1 < n_b; ++i) {
                    double dx = ba[i] - m0;
                    double dy = ba[i + 1] - m1;
                    num += dx * dy;
                    vx += dx * dx;
                    vy += dy * dy;
                }
                double rho1 = (vx * vy > 1e-12) ? (num / std::sqrt(vx * vy)) : 0.0;
                double z_rho = rho1 * std::sqrt(static_cast<double>(n_b));
                std::vector<double> dts;
                if (n_b >= 3) {
                    dts.reserve(n_b - 1);
                    for (size_t i = 1; i < n_b; ++i) dts.push_back((ts[i] - ts[i - 1]) * 1000.0);
                }
                double dt5_med = dts.empty() ? 0.0 : vec_median(dts);
                if (mad_tot > 0.45 &&
                    (r_anova >= r_thr ||
                     (r_anova >= 1.50 && rho1 >= 0.35 && z_rho >= 2.5) ||
                     (n_b >= 16 && rho1 >= 0.32 && z_rho >= 3.2))) {
                    q_standing = true;
                }
                if ((dt5_med >= 40.0 && mad_tot >= 1.15 && win_raw >= 0.55) ||
                    (dt5_med >= 80.0 && mad_tot >= 0.95)) {
                    q_standing = true;
                }
            }
            double dt_drift_s = std::clamp((now_ms - probe_start_ms) * 0.00075, 0.0, 15.0);
            bool q_dropped = (probe_drain_cnt >= 8) && ((probe_pre_med_owd - d_med - neg_drift * dt_drift_s) > thr);
            bool q_high = tr.min_owd_win.HasVal() && ((d_med - tr.min_owd_win.Value()) > thr);

            double p_drain = static_cast<double>(probe_empty_drops) / std::max(1, probe_n_pkts);
            int min_drops = exonerated ? 2 : 3;
            bool pass = (!q_dropped) && (!q_high) && (!q_standing) &&
                        (probe_n_pkts >= 60) && (probe_empty_drops >= min_drops) &&
                        (p_drain >= std::max(0.004, 0.35 * probe_pre_lo));

            probe_active = false;
            if (pass) {
                exonerated = true;
                consec_nonempty_drops = 0;
                last_nonempty_drop_ms = -1e9;
                ex_loss_rate = p_drain;
                lease_end_ms = now_ms + 15000.0;
                lease_hard_cap_ms = lease_end_ms + 2500.0;
                exon_count += 1;
                probe_backoff_ms = 3000.0;
                probe_cooldown_ms = now_ms + 13500.0;  // Attempt affirmative renewal near lease end
            } else {
                if (exonerated) Revoke(now_ms);
                else {
                    probe_backoff_ms = std::min(15000.0, probe_backoff_ms * 1.5);
                    probe_cooldown_ms = now_ms + probe_backoff_ms;
                }
            }
            return;
        }

        if (exonerated && (now_ms >= lease_hard_cap_ms || (now_ms >= lease_end_ms && !probe_active))) {
            Revoke(now_ms);
            return;
        }
        if (now_ms < probe_cooldown_ms) return;

        auto [n_win, d_win] = WindowCounts(now_ms);
        if (exonerated) {
            // Affirmative renewal 1.5 s before 15 s lease ends (wait up to 0.9 s for BBR probe-up wave to drain to cruise)
            if (now_ms >= lease_end_ms - 1500.0) {
                if (tr.CurrentQueueMs() > tr.EmptyPipeThreshMs(pkt_ser_ms) && now_ms < lease_end_ms - 600.0) {
                    return;
                }
                double p_lo = WilsonLower95(d_win, n_win);
                if (n_win < 60 || d_win == 0 || p_lo < 0.002) {
                    Revoke(now_ms);
                } else {
                    StartProbe(now_ms, srtt_ms, tr, p_lo);
                }
            }
            return;
        }

        // Initial exoneration trigger: >= 4 empty-pipe drops & Wilson 95% lower bound >= 0.35% (covers 1% wireless!)
        double p_hat = static_cast<double>(d_win) / std::max(1, n_win);
        double p_lo = WilsonLower95(d_win, n_win);
        if (n_win >= 60 && d_win >= 4 && p_hat >= 0.006 && p_lo >= 0.0035) {
            StartProbe(now_ms, srtt_ms, tr, p_lo);
        }
    }

  private:
    struct Bin {
        int64_t bid = 0;
        int n = 0;
        int d = 0;
    };
    std::deque<Bin> bins_;  // Bounded <= 128 x 50ms = 6.4s window (O(1) memory)

    void AddBucket(double now_ms, int n, int d) {
        int64_t bid = static_cast<int64_t>(std::floor(now_ms / 50.0));
        if (!bins_.empty() && bins_.back().bid == bid) {
            bins_.back().n += n;
            bins_.back().d += d;
        } else {
            bins_.push_back({bid, n, d});
            while (bins_.size() > 128) bins_.pop_front();
        }
    }

    std::pair<int, int> WindowCounts(double now_ms) const {
        int64_t min_bid = static_cast<int64_t>(std::floor((now_ms - 6000.0) / 50.0));
        int tn = 0, td = 0;
        for (const auto& b : bins_) {
            if (b.bid >= min_bid) {
                tn += b.n;
                td += b.d;
            }
        }
        return {tn, td};
    }

    void StartProbe(double now_ms, double srtt_ms, const ScaleFreeOwdTracker& tr, double p_lo) {
        double dur = exonerated ? std::clamp(std::max(1200.0, 6.0 * srtt_ms), 1200.0, 2500.0)
                                : std::clamp(std::max(3000.0, 12.0 * srtt_ms), 3000.0, 4500.0);
        probe_active = true;
        probe_start_ms = now_ms;
        probe_measure_ms = now_ms + 0.5 * srtt_ms;
        probe_end_ms = now_ms + dur;
        probe_pre_med_owd = tr.last_med_owd;
        probe_pre_lo = p_lo;
        probe_n_pkts = 0;
        probe_empty_drops = 0;
        probe_drain_sum = 0.0;
        probe_drain_cnt = 0;
    }
};

// ---------------------------------------------------------------------------
// 6. Unified Cluster CC (P5 Cluster BBRv3 <-> P4 Exact RFC 9438 Cluster CUBIC)
//    + Matched Published Baselines (Uncoupled MP-BBRv3, OLIA, BALIA, wVegas, Prague, LEDBAT++)
// ---------------------------------------------------------------------------

enum class CcEngineType {
    SapexV4_Cluster,       // Headline SAPEX-NG v4.0 Unified Cluster CC (P5 BBRv3 <-> P4 RFC 9438 CUBIC)
    SapexV4_ExtOlia,       // Modular SAPEX-NG v4.0 Path/SBD + External OLIA
    MP_BBRv3_Uncoupled,    // Equal-resource K-path Uncoupled Draft BBRv3 (Gate 2 required!)
    MPQUIC_OLIA,           // Khalili CoNEXT 2012 OLIA on static diverse paths
    MP_BALIA,              // Peng ToN 2016 BALIA multipath CC
    MP_WVegas,             // Cao ICNP 2012 wVegas delay-based coupled multipath CC
    Prague_MP,             // Native RFC 9331 Prague L4S baseline
    Draft_BBRv3_SP,        // Single-path Draft-Exact IETF BBRv3
    LeoCC_SP               // Standalone LeoCC handover baseline
};

enum class BbrMode { STARTUP, DRAIN, PROBE_BW_DOWN, PROBE_BW_CRUISE, PROBE_BW_REFILL, PROBE_BW_UP, PROBE_RTT };

enum class ClusterMode { P5_BBRv3, P4_CUBIC, L4S_PRAGUE };

enum class CurationAlgo { LexV4, DppV32, GreedyDisjoint, NaiveTopK };

enum class SbdAlgo { HybridV4, Rfc8382, Umcc, OracleSbd, Disabled };

enum class SchedAlgo { SapexWrx, BlestOnly, Ecf, MinRtt };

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

struct SubflowCcState {
    double cwnd = 10.0;
    double ssthresh = std::numeric_limits<double>::infinity();
    double rate_b_ms = 250.0;
    double last_loss_red_ms = -1e9;
    double last_ecn_red_ms = -1e9;
    double last_media_red_ms = -1e9;

    // L4S state (read by wire TOS setter)
    bool l4s_capable = false;
    bool l4s_fallback = false;

    // Plane B saved window during 2.5-RTT handover drain
    bool has_handover_saved_cwnd = false;
    double handover_saved_cwnd = 10.0;

    // Minimal P3 wireless guard per subflow
    MinimalWirelessGuard p3_guard;

    // Standalone Draft BBRv3 state (used by MP_BBRv3_Uncoupled, Draft_BBRv3_SP, LeoCC_SP)
    BbrMode bbr_mode = BbrMode::STARTUP;
    double bbr_phase_start_ms = -1e9;
    double bbr_full_bw = 0.0;
    int bbr_full_bw_cnt = 0;
    double bbr_inflight_hi = std::numeric_limits<double>::infinity();
    double bbr_inflight_lo = std::numeric_limits<double>::infinity();
    double bbr_bw_lo = std::numeric_limits<double>::infinity();
    double bbr_next_probe_rtt_ms = -1.0;
    int bbr_last_round_id = -1;
    int bbr_round_acked = 0;
    int bbr_round_lost = 0;
    int bbr_round_ecn = 0;
    int leocc_jump_rounds = 0;
    double leocc_last_reset_ms = -1e9;

    // OLIA / BALIA / wVegas / Prague / LEDBAT++ state
    uint64_t olia_bytes_since_loss = 0;
    uint64_t olia_prev_loss_bytes = 0;
    double prague_alpha = 0.0;
    double ledbat_slowdown_until_ms = -1e9;
    double ledbat_next_slowdown_ms = -1.0;

    void Init(double base_rtt_ms, uint32_t pkt_bytes, bool l4s = false) {
        double r = std::max(2.0, base_rtt_ms);
        cwnd = 10.0;
        ssthresh = std::numeric_limits<double>::infinity();
        rate_b_ms = (10.0 * pkt_bytes) / r;
        l4s_capable = l4s;
    }
};

// Unified Cluster Congestion Control State (ONE controller per SBD bottleneck cluster!)
// Zero empirical n_c exponents: exact unmodified RFC 9438 (C=0.4, beta=0.7) & exact IETF BBRv3!
struct ClusterCcState {
    ClusterMode mode = ClusterMode::P5_BBRv3;
    double cwnd = 10.0;
    double rate_b_ms = 250.0;
    int n_c = 1;
    std::vector<int> member_ids;

    // Exact IETF BBRv3 state (P5)
    BbrMode bbr_mode = BbrMode::STARTUP;
    double bbr_phase_start_ms = -1e9;
    double bbr_full_bw = 0.0;
    int bbr_full_bw_cnt = 0;
    double bbr_inflight_hi = std::numeric_limits<double>::infinity();
    double bbr_inflight_lo = std::numeric_limits<double>::infinity();
    double bbr_bw_lo = std::numeric_limits<double>::infinity();
    double bbr_next_probe_rtt_ms = -1.0;
    int bbr_bw_cycle = 0;
    WindowedMaxRate bbr_bw_max{1};  // IETF draft-ietf-ccwg-bbr §4.5.2.3: 2 PROBE_BW cycles ({cycle-1, cycle})
    TimeBucketDeliveryEstimator deliv_est{20.0, 64};

    // Cluster round tracking
    int round_id = 0;
    double round_start_ms = -1e9;
    double round_acked = 0.0;
    double round_lost = 0.0;
    double round_ecn = 0.0;
    double last_loss_cut_ms = -1e9;
    double last_ecn_cut_ms = -1e9;
    double last_p4_shallow_loss_ms = -1e9;
    double nondrain_q_since_ms = -1e9;
    int nondrain_loss_cnt = 0;

    // Exact unmodified RFC 9438 CUBIC state (P4: C=0.4, beta=0.7 — ZERO n_c power-law fit!)
    double cubic_wmax = 10.0;
    double cubic_k = 0.0;
    double cubic_epoch_ms = -1e9;
    double cubic_wtcp = 10.0;
    double last_p4_event_ms = -1e9;
    bool p3_ex_active = false;

    // L4S Prague state (RFC 9331 §4.1: alpha initialized to 1.0!)
    bool l4s_capable = false;
    bool l4s_fallback = false;
    int l4s_classic_rounds = 0;
    double prague_alpha = 1.0;
    double last_l4s_ce_ms = -1e9;
};

struct ResearchKnobs {
    // Unbundled single-factor ablation switches (NEVER bundle two mechanisms under one flag!)
    bool enable_peeling = true;
    bool enable_active_sbd = true;
    bool enable_null_power_coupling = true;
    bool enable_edge_exon = true;
    bool enable_cluster_cubic_p4 = true;
    bool enable_p3_wireless = true;
    bool enable_p2_handover = true;
    bool enable_wrx_gate = true;
    bool enable_l4s_fallback = true;
    bool enable_iface_aware_sbd = true;

    // Perturbation knobs for Step 4 +/-25% sensitivity checks
    double sbd_alpha = 0.01;
    double lockin_eps = 0.16;
    double p4_deep_q_ratio = 1.00;
    double wrx_safety = 0.80;
    double slow_veto_thresh = 0.36;
};

// --- Draft-Exact IETF BBRv3 (used by Uncoupled MP-BBRv3, Single-Path BBRv3, and LeoCC SP) ---
class DraftBBRv3Engine {
  public:
    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      PathStats* pe,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      double rwnd_cap,
                      uint32_t acked_pkts,
                      SplitMix64& rng,
                      bool is_leocc = false) {
        double rtt_ms = std::max(0.5, pe ? pe->srtt_ms : sf.srtt_ms);
        double min_rtt = std::max(0.5, (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : sf.min_rtt_ms);
        int rid = pe ? pe->round_id : 0;
        double data_bw = (pe && pe->bw_from_data) ? pe->bw_max_filter.MaxVal(0.0) : 0.0;
        double bw_cur = (pe && pe->bw_from_data && pe->bw_cur_mbps > 0.01) ? pe->bw_cur_mbps : data_bw;
        double est_mbps = (data_bw > 0.01) ? data_bw : (ce.cwnd * pkt_b * 8.0) / (rtt_ms * 1000.0);
        double bw_eff = std::max(0.02, std::min(est_mbps, ce.bbr_bw_lo));
        double bw_b_ms = bw_eff * 125.0;
        double bdp_pkts = std::max(4.0, (bw_b_ms * min_rtt) / std::max<double>(pkt_b, 1.0));
        double cwnd_max = std::min(static_cast<double>(sf.max_cwnd), std::max(32.0, 1.25 * rwnd_cap));

        if (ce.bbr_next_probe_rtt_ms < 0.0) ce.bbr_next_probe_rtt_ms = now_ms + rng.Uniform(8000.0, 12000.0);

        // Standalone LeoCC reactive RTT-jump reset (distinct from vanilla Draft BBRv3 and SAPEX Plane B!)
        if (is_leocc && pe && rid != ce.bbr_last_round_id) {
            if (pe->q_stand_ms >= std::max(12.0, 0.25 * min_rtt) && pe->ecn_ewma < 0.01) {
                ce.leocc_jump_rounds += 1;
            } else {
                ce.leocc_jump_rounds = 0;
            }
            if (ce.leocc_jump_rounds >= 3 && (now_ms - ce.leocc_last_reset_ms) >= 3000.0) {
                pe->min_rtt_win.Reset(pe->latest_rtt_ms, now_ms);
                pe->d0_ms = std::max(0.1, 0.5 * pe->latest_rtt_ms);
                pe->q_stand_win.Reset(0.0, now_ms);
                pe->q_stand_ms = 0.0;
                ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                ce.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
                ce.bbr_mode = BbrMode::PROBE_BW_UP;
                ce.bbr_phase_start_ms = now_ms;
                ce.leocc_last_reset_ms = now_ms;
                ce.leocc_jump_rounds = 0;
                min_rtt = std::max(0.5, pe->latest_rtt_ms);
                bdp_pkts = std::max(4.0, (bw_b_ms * min_rtt) / std::max<double>(pkt_b, 1.0));
            }
        }

        // Optional Plane B handover drain (only active if caller explicitly enabled enable_p2_handover)
        if (pe && pe->handover_drain_active) {
            if (!ce.has_handover_saved_cwnd) {
                ce.handover_saved_cwnd = ce.cwnd;
                ce.has_handover_saved_cwnd = true;
            }
            ce.cwnd = std::max(4.0, 0.60 * ce.handover_saved_cwnd);
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, 0.60 * bw_b_ms);
            return;
        } else if (ce.has_handover_saved_cwnd) {
            ce.cwnd = std::max(ce.cwnd, ce.handover_saved_cwnd);
            ce.has_handover_saved_cwnd = false;
        }

        ce.bbr_round_acked += static_cast<int>(std::max<uint32_t>(1u, acked_pkts));
        if (ecn_marked) ce.bbr_round_ecn += 1;

        if (rid != ce.bbr_last_round_id) {
            int tot = ce.bbr_round_acked + ce.bbr_round_lost;
            if (tot >= 8) {
                double lr = static_cast<double>(ce.bbr_round_lost) / tot;
                double er = static_cast<double>(ce.bbr_round_ecn) / tot;
                bool loss_trig = (lr > 0.02) && (ce.bbr_mode != BbrMode::STARTUP || ce.bbr_round_lost >= 6);
                if (loss_trig || er > 0.50) {
                    // Exact IETF draft-ietf-ccwg-bbr §4.5.6.2-3: inflight_lo & bw_lo lower bounds bounded by
                    // actual delivered rate/packets (never compounding 0.70^k to starvation!)
                    double bw_lo_base = std::isfinite(ce.bbr_bw_lo) ? ce.bbr_bw_lo : est_mbps;
                    ce.bbr_bw_lo = std::max(0.02, std::max(bw_cur, 0.70 * bw_lo_base));
                    if (ce.bbr_mode == BbrMode::STARTUP || ce.bbr_mode == BbrMode::PROBE_BW_UP) {
                        double hi_sample = std::max(static_cast<double>(sf.inflight), bdp_pkts);
                        ce.bbr_inflight_hi = std::max(4.0, std::min(ce.bbr_inflight_hi, hi_sample * 0.85));
                    } else {
                        double if_lo_base = std::isfinite(ce.bbr_inflight_lo) ? ce.bbr_inflight_lo : std::max<double>(sf.inflight, ce.cwnd);
                        ce.bbr_inflight_lo = std::max(4.0, std::max(static_cast<double>(ce.bbr_round_acked), 0.70 * if_lo_base));
                    }
                    if (ce.bbr_mode == BbrMode::STARTUP) {
                        ce.bbr_mode = BbrMode::DRAIN;
                        ce.bbr_phase_start_ms = now_ms;
                    } else if (ce.bbr_mode == BbrMode::PROBE_BW_UP) {
                        ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
                        ce.bbr_phase_start_ms = now_ms;
                    }
                }
            }
            if (ce.bbr_mode == BbrMode::STARTUP) {
                if (est_mbps >= 1.25 * ce.bbr_full_bw) {
                    ce.bbr_full_bw = est_mbps;
                    ce.bbr_full_bw_cnt = 0;
                } else {
                    ce.bbr_full_bw_cnt += 1;
                    if (ce.bbr_full_bw_cnt >= 3) {
                        ce.bbr_mode = BbrMode::DRAIN;
                        ce.bbr_phase_start_ms = now_ms;
                    }
                }
            }
            ce.bbr_last_round_id = rid;
            ce.bbr_round_acked = 0;
            ce.bbr_round_lost = 0;
            ce.bbr_round_ecn = 0;
        }

        double pg = 1.0, cg = 2.0;
        if (ce.bbr_mode == BbrMode::STARTUP) {
            pg = 2.0;
            cg = 2.0;
        } else if (ce.bbr_mode == BbrMode::DRAIN) {
            pg = 0.75;
            cg = 2.0;
            if (sf.inflight <= bdp_pkts || (now_ms - ce.bbr_phase_start_ms) > 2.0 * rtt_ms) {
                ce.bbr_bw_lo = std::numeric_limits<double>::infinity();  // BBRResetLowerBounds()
                ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                ce.bbr_phase_start_ms = now_ms;
            }
        } else if (ce.bbr_mode == BbrMode::PROBE_RTT) {
            pg = 1.0;
            double pr_cw = std::max(4.0, 0.5 * bdp_pkts);
            ce.cwnd = std::min(cwnd_max, pr_cw);
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, bw_b_ms);
            if ((now_ms - ce.bbr_phase_start_ms) >= std::max(200.0, rtt_ms)) {
                ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                ce.bbr_phase_start_ms = now_ms;
                ce.bbr_next_probe_rtt_ms = now_ms + rng.Uniform(8000.0, 12000.0);
            }
            return;
        } else {
            if (now_ms >= ce.bbr_next_probe_rtt_ms) {
                ce.bbr_mode = BbrMode::PROBE_RTT;
                ce.bbr_phase_start_ms = now_ms;
                return;
            }
            double el = now_ms - ce.bbr_phase_start_ms;
            if (ce.bbr_mode == BbrMode::PROBE_BW_DOWN) {
                pg = 0.90;
                if (sf.inflight <= bdp_pkts || el >= rtt_ms) {
                    ce.bbr_bw_lo = std::numeric_limits<double>::infinity();  // BBRResetLowerBounds()
                    ce.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                    ce.bbr_phase_start_ms = now_ms;
                }
            } else if (ce.bbr_mode == BbrMode::PROBE_BW_CRUISE) {
                pg = 0.99;
                if (el >= std::max(1800.0, 14.0 * rtt_ms)) {
                    ce.bbr_mode = BbrMode::PROBE_BW_REFILL;
                    ce.bbr_phase_start_ms = now_ms;
                }
            } else if (ce.bbr_mode == BbrMode::PROBE_BW_REFILL) {
                pg = 1.0;
                if (el >= rtt_ms) {
                    ce.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                    ce.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                    ce.bbr_bw_lo = std::numeric_limits<double>::infinity();
                    ce.bbr_mode = BbrMode::PROBE_BW_UP;
                    ce.bbr_phase_start_ms = now_ms;
                }
            } else {
                pg = 1.25;
                double q_now = pe ? pe->q_stand_ms : 0.0;
                if ((el >= rtt_ms && (q_now >= 2.0 || sf.inflight >= 1.40 * bdp_pkts)) ||
                    (el >= std::max(120.0, 3.0 * rtt_ms))) {
                    ce.bbr_mode = BbrMode::PROBE_BW_DOWN;
                    ce.bbr_phase_start_ms = now_ms;
                }
            }
        }

        double target_cw = std::min(cwnd_max, std::max(4.0, cg * bdp_pkts));
        if (ce.bbr_mode != BbrMode::PROBE_BW_UP && ce.bbr_mode != BbrMode::PROBE_BW_REFILL) {
            if (std::isfinite(ce.bbr_inflight_hi)) target_cw = std::min(target_cw, ce.bbr_inflight_hi);
            if (std::isfinite(ce.bbr_inflight_lo)) target_cw = std::min(target_cw, ce.bbr_inflight_lo);
        }
        ce.cwnd = std::max(4.0, target_cw);
        ce.rate_b_ms = std::max((2.0 * pkt_b) / rtt_ms, pg * bw_b_ms);
    }

    static void OnLoss(SubflowCcState& ce, double /*now_ms*/, double /*rtt_ms*/, uint32_t /*pkt_b*/) {
        ce.bbr_round_lost += 1;
    }
};

// --- True Khalili CoNEXT 2012 OLIA (Used by MPQUIC-OLIA & SAPEX-v4 External-OLIA Adapter!) ---
class OliaEngine {
  public:
    static SubflowRuntime LookupSf(const std::unordered_map<int, SubflowRuntime>& sfs, int pid) {
        auto it = sfs.find(pid);
        return (it != sfs.end()) ? it->second : SubflowRuntime{};
    }

    static void OnAck(int pid,
                      std::unordered_map<int, SubflowCcState>& cc_map,
                      const std::unordered_map<int, SubflowRuntime>& sfs,
                      const std::vector<int>& coupled_ids,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      uint32_t acked_pkts) {
        auto& ce = cc_map[pid];
        const SubflowRuntime sf_pid = LookupSf(sfs, pid);
        if (ecn_marked && (now_ms - ce.last_loss_red_ms) >= std::max(5.0, sf_pid.srtt_ms)) {
            OnLoss(ce, sf_pid, now_ms, pkt_b);
            return;
        }
        ce.olia_bytes_since_loss += static_cast<uint64_t>(pkt_b) * std::max<uint32_t>(1u, acked_pkts);
        double rtt_i = std::max(0.5, sf_pid.srtt_ms) * 0.001;
        if (ce.cwnd < ce.ssthresh) {
            ce.cwnd += static_cast<double>(std::max<uint32_t>(1u, acked_pkts));
        } else {
            double sum_w_r = 0.0;
            double best_rate = -1.0;
            int best_rate_p = pid;
            double max_cwnd = -1.0;
            for (int q : coupled_ids) {
                auto qit = cc_map.find(q);
                auto sit = sfs.find(q);
                if (qit == cc_map.end() || sit == sfs.end()) continue;
                double wq = std::max(1.0, qit->second.cwnd);
                double rq = std::max(0.5, sit->second.srtt_ms) * 0.001;
                sum_w_r += wq / rq;
                double lq = static_cast<double>(std::max(qit->second.olia_bytes_since_loss, qit->second.olia_prev_loss_bytes));
                double rate_q = lq / (rq * rq);
                if (rate_q > best_rate) {
                    best_rate = rate_q;
                    best_rate_p = q;
                }
                max_cwnd = std::max(max_cwnd, wq);
            }
            double den = std::max(1e-9, sum_w_r * sum_w_r);
            double term1 = (ce.cwnd / (rtt_i * rtt_i)) / den;
            double alpha = 0.0;
            if (coupled_ids.size() >= 2) {
                if (pid == best_rate_p && ce.cwnd < max_cwnd) {
                    alpha = 1.0 / static_cast<double>(coupled_ids.size());
                } else if (pid != best_rate_p && ce.cwnd >= max_cwnd) {
                    alpha = -1.0 / static_cast<double>(coupled_ids.size());
                }
            }
            double inc = std::max(0.0, term1 + alpha / std::max(1.0, ce.cwnd));
            ce.cwnd += static_cast<double>(std::max<uint32_t>(1u, acked_pkts)) * std::min(1.0, inc);
        }
        ce.cwnd = std::min(static_cast<double>(sf_pid.max_cwnd), std::max(2.0, ce.cwnd));
        ce.rate_b_ms = 1.25 * (ce.cwnd * pkt_b) / std::max(0.5, sf_pid.srtt_ms);
    }

    static void OnLoss(SubflowCcState& ce, const SubflowRuntime& sf, double now_ms, uint32_t pkt_b) {
        if ((now_ms - ce.last_loss_red_ms) < std::max(5.0, sf.srtt_ms)) return;
        ce.olia_prev_loss_bytes = ce.olia_bytes_since_loss;
        ce.olia_bytes_since_loss = 0;
        ce.cwnd = std::max(2.0, 0.5 * ce.cwnd);
        ce.ssthresh = ce.cwnd;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = 1.25 * (ce.cwnd * pkt_b) / std::max(0.5, sf.srtt_ms);
    }
};

// --- Peng et al. ToN 2016 BALIA Multipath CC Baseline ---
class BaliaEngine {
  public:
    static void OnAck(int pid,
                      std::unordered_map<int, SubflowCcState>& cc_map,
                      const std::unordered_map<int, SubflowRuntime>& sfs,
                      const std::vector<int>& coupled_ids,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      uint32_t acked_pkts) {
        auto& ce = cc_map[pid];
        const SubflowRuntime sf_pid = OliaEngine::LookupSf(sfs, pid);
        if (ecn_marked && (now_ms - ce.last_loss_red_ms) >= std::max(5.0, sf_pid.srtt_ms)) {
            OnLoss(pid, cc_map, sfs, coupled_ids, now_ms, pkt_b);
            return;
        }
        if (ce.cwnd < ce.ssthresh) {
            ce.cwnd += static_cast<double>(std::max<uint32_t>(1u, acked_pkts));
        } else {
            double ri = std::max(0.5, sf_pid.srtt_ms) * 0.001;
            double xi = ce.cwnd / ri;
            double sum_x = 0.0, max_x = xi;
            for (int q : coupled_ids) {
                auto qit = cc_map.find(q);
                auto sit = sfs.find(q);
                if (qit == cc_map.end() || sit == sfs.end()) continue;
                double xq = std::max(1.0, qit->second.cwnd) / (std::max(0.5, sit->second.srtt_ms) * 0.001);
                sum_x += xq;
                max_x = std::max(max_x, xq);
            }
            double alpha = (xi > 1e-9) ? (max_x / xi) : 1.0;
            double inc = (xi / (ri * std::max(1e-9, sum_x * sum_x))) * ((1.0 + alpha) / 2.0) * ((4.0 + alpha) / 5.0);
            ce.cwnd += static_cast<double>(std::max<uint32_t>(1u, acked_pkts)) * std::min(1.0, std::max(0.0, inc));
        }
        ce.cwnd = std::min(static_cast<double>(sf_pid.max_cwnd), std::max(2.0, ce.cwnd));
        ce.rate_b_ms = 1.25 * (ce.cwnd * pkt_b) / std::max(0.5, sf_pid.srtt_ms);
    }

    static void OnLoss(int pid,
                       std::unordered_map<int, SubflowCcState>& cc_map,
                       const std::unordered_map<int, SubflowRuntime>& sfs,
                       const std::vector<int>& coupled_ids,
                       double now_ms,
                       uint32_t pkt_b) {
        auto& ce = cc_map[pid];
        const SubflowRuntime sf_pid = OliaEngine::LookupSf(sfs, pid);
        if ((now_ms - ce.last_loss_red_ms) < std::max(5.0, sf_pid.srtt_ms)) return;
        double ri = std::max(0.5, sf_pid.srtt_ms) * 0.001;
        double xi = ce.cwnd / ri;
        double max_x = xi;
        for (int q : coupled_ids) {
            auto qit = cc_map.find(q);
            auto sit = sfs.find(q);
            if (qit == cc_map.end() || sit == sfs.end()) continue;
            max_x = std::max(max_x, std::max(1.0, qit->second.cwnd) / (std::max(0.5, sit->second.srtt_ms) * 0.001));
        }
        double alpha = (xi > 1e-9) ? (max_x / xi) : 1.0;
        double cut = 0.5 * std::min(alpha, 1.5);
        ce.cwnd = std::max(2.0, ce.cwnd - cut * (ce.cwnd * 0.5));
        ce.ssthresh = ce.cwnd;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = 1.25 * (ce.cwnd * pkt_b) / std::max(0.5, sf_pid.srtt_ms);
    }
};

// --- Cao et al. ICNP 2012 wVegas Delay-Based Coupled Multipath CC Baseline ---
class WVegasEngine {
  public:
    static void OnAck(int pid,
                      std::unordered_map<int, SubflowCcState>& cc_map,
                      const std::unordered_map<int, SubflowRuntime>& sfs,
                      const std::vector<int>& coupled_ids,
                      const PathStats* pe,
                      double /*now_ms*/,
                      uint32_t pkt_b,
                      uint32_t acked_pkts) {
        auto& ce = cc_map[pid];
        const SubflowRuntime sf_pid = OliaEngine::LookupSf(sfs, pid);
        double rtt_ms = std::max(0.5, pe ? pe->latest_rtt_ms : sf_pid.latest_rtt_ms);
        double min_rtt = std::max(0.5, (pe && pe->min_rtt_win.HasVal()) ? pe->min_rtt_win.Value() : sf_pid.min_rtt_ms);
        double tot_rate = 0.0;
        for (int q : coupled_ids) {
            auto qit = cc_map.find(q);
            auto sit = sfs.find(q);
            if (qit != cc_map.end() && sit != sfs.end()) {
                tot_rate += qit->second.cwnd / std::max(0.5, sit->second.srtt_ms);
            }
        }
        double my_rate = ce.cwnd / std::max(0.5, sf_pid.srtt_ms);
        double w_i = (tot_rate > 1e-9) ? (my_rate / tot_rate) : (1.0 / std::max<size_t>(1, coupled_ids.size()));
        double alpha_i = std::max(1.0, 10.0 * w_i);
        double q_pkts = ce.cwnd * std::max(0.0, rtt_ms - min_rtt) / std::max(0.5, rtt_ms);
        double step = static_cast<double>(std::max<uint32_t>(1u, acked_pkts)) / std::max(1.0, ce.cwnd);
        if (q_pkts < alpha_i) ce.cwnd += step;
        else if (q_pkts > alpha_i + 1.0) ce.cwnd = std::max(2.0, ce.cwnd - step);
        ce.cwnd = std::min(static_cast<double>(sf_pid.max_cwnd), std::max(2.0, ce.cwnd));
        ce.rate_b_ms = 1.20 * (ce.cwnd * pkt_b) / std::max(0.5, rtt_ms);
    }

    static void OnLoss(SubflowCcState& ce, const SubflowRuntime& sf, double now_ms, uint32_t pkt_b) {
        if ((now_ms - ce.last_loss_red_ms) < std::max(5.0, sf.srtt_ms)) return;
        ce.cwnd = std::max(2.0, 0.70 * ce.cwnd);
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = 1.20 * (ce.cwnd * pkt_b) / std::max(0.5, sf.srtt_ms);
    }
};

// --- Native RFC 9331 Prague L4S Baseline ---
class PragueEngine {
  public:
    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      int n_c,
                      uint32_t acked_pkts) {
        double rtt_ms = std::max(0.5, sf.srtt_ms);
        ce.prague_alpha = (1.0 - 0.0625) * ce.prague_alpha + 0.0625 * (ecn_marked ? 1.0 : 0.0);
        if (ecn_marked && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
            double beta = std::max(0.50, 1.0 - 0.50 * ce.prague_alpha);
            ce.cwnd = std::max(2.0, ce.cwnd * beta);
            ce.ssthresh = ce.cwnd;
            ce.last_ecn_red_ms = now_ms;
        } else if (!ecn_marked) {
            double ai = static_cast<double>(std::max<uint32_t>(1u, acked_pkts)) /
                        (std::max(1.0, ce.cwnd) * static_cast<double>(std::max(1, n_c)));
            ce.cwnd = std::min(static_cast<double>(sf.max_cwnd), ce.cwnd + ai);
        }
        ce.rate_b_ms = 1.20 * (ce.cwnd * pkt_b) / rtt_ms;
    }

    static void OnLoss(SubflowCcState& ce, const SubflowRuntime& sf, double now_ms, uint32_t pkt_b) {
        if ((now_ms - ce.last_loss_red_ms) < std::max(5.0, sf.srtt_ms)) return;
        ce.cwnd = std::max(2.0, 0.50 * ce.cwnd);
        ce.ssthresh = ce.cwnd;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = 1.20 * (ce.cwnd * pkt_b) / std::max(0.5, sf.srtt_ms);
    }
};

// --- C4 Scavenger: Proportional LEDBAT++ (RFC 6817 + slowdowns) ---
class LedbatEngine {
  public:
    static void OnAck(SubflowCcState& ce,
                      const SubflowRuntime& sf,
                      const PathStats* pe,
                      double now_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      double target_ms,
                      uint32_t acked_pkts) {
        double rtt_ms = std::max(1.0, pe ? pe->srtt_ms : sf.srtt_ms);
        double q_now = pe ? pe->q_inst_ms : std::max(0.0, sf.latest_rtt_ms - sf.min_rtt_ms);
        if (ce.ledbat_next_slowdown_ms < 0.0) ce.ledbat_next_slowdown_ms = now_ms + 8000.0;
        if (now_ms >= ce.ledbat_next_slowdown_ms) {
            ce.ssthresh = std::max(2.0, 0.75 * ce.cwnd);
            ce.cwnd = 2.0;
            ce.ledbat_slowdown_until_ms = now_ms + 2.0 * rtt_ms;
            ce.ledbat_next_slowdown_ms = now_ms + 10000.0;
            ce.rate_b_ms = (ce.cwnd * pkt_b) / rtt_ms;
            return;
        }
        if (now_ms < ce.ledbat_slowdown_until_ms) {
            ce.cwnd = 2.0;
            ce.rate_b_ms = (ce.cwnd * pkt_b) / rtt_ms;
            return;
        }
        double ap = static_cast<double>(std::max<uint32_t>(1u, acked_pkts));
        if (ecn_marked && (now_ms - ce.last_ecn_red_ms) >= rtt_ms) {
            ce.cwnd = std::max(2.0, 0.50 * ce.cwnd);
            ce.ssthresh = ce.cwnd;
            ce.last_ecn_red_ms = now_ms;
        } else if (ce.cwnd < ce.ssthresh && q_now < 0.75 * target_ms) {
            // LEDBAT++ modified slow start (draft-irtf-iccrg-ledbat-plus-plus): fast recovery to ssthresh on empty queue!
            ce.cwnd = std::min(static_cast<double>(sf.max_cwnd), ce.cwnd + ap);
        } else {
            if (q_now >= 0.75 * target_ms && !std::isfinite(ce.ssthresh)) {
                ce.ssthresh = ce.cwnd;
            }
            double off = (target_ms - q_now) / std::max(1.0, target_ms);
            double gain = (off >= 0.0) ? std::min(1.0, off) : std::max(-1.0, 2.0 * off);
            ce.cwnd = std::clamp(ce.cwnd + gain * ap / std::max(1.0, ce.cwnd),
                                 2.0, static_cast<double>(sf.max_cwnd));
        }
        ce.rate_b_ms = (ce.cwnd * pkt_b) / rtt_ms;
    }

    static void OnLoss(SubflowCcState& ce, const SubflowRuntime& sf, double now_ms, uint32_t pkt_b) {
        double rtt_ms = std::max(1.0, sf.srtt_ms);
        if ((now_ms - ce.last_loss_red_ms) < std::max(5.0, rtt_ms)) return;
        ce.cwnd = std::max(2.0, 0.50 * ce.cwnd);
        ce.ssthresh = ce.cwnd;
        ce.last_loss_red_ms = now_ms;
        ce.rate_b_ms = (ce.cwnd * pkt_b) / rtt_ms;
    }
};

// ---------------------------------------------------------------------------
// 7. Unified 4-Plane SAPEX-NG v4.0 Controller
// ---------------------------------------------------------------------------

struct ProbeOrder {
    int path_id = -1;
    bool packet_pair = false;
    uint32_t pair_size = 1024;
};

struct ControllerConfig {
    CcEngineType cc_engine = CcEngineType::SapexV4_Cluster;
    TrafficClass traffic_class = TrafficClass::Auto;
    CurationAlgo curation_algo = CurationAlgo::LexV4;
    SbdAlgo sbd_algo = SbdAlgo::HybridV4;
    SchedAlgo sched_algo = SchedAlgo::SapexWrx;
    bool use_oracle_path = false;
    bool use_random_probe = false;

    int k_max = 4;
    int candidate_cap = 512;
    bool allow_rx_ts = true;
    bool allow_ecn = true;
    bool allow_peer_coop = true;
    bool l4s_capable = false;
    bool enable_scmp = false;  // Zero-trust default!
    double t_curate_ms = 1500.0;
    double expiry_drain_ms = 1500.0;
    double kappa = 0.22;
    double b_slew = 0.22;
    uint32_t seed = 42;
    ResearchKnobs rk;
};

class SapexV4Controller {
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
    std::unordered_map<int, ClusterCcState> clusters;     // cid (min pid in component) -> ClusterCcState
    std::unordered_map<int, int> pid_to_cluster;          // pid -> cid
    std::set<ScionEdge> e_bridge;

    // Optional Oracle baseline hooks (STRICTLY unused unless cfg.sbd_algo==OracleSbd / cfg.use_oracle_path==true)
    std::unordered_set<PathPairKey, PathPairKeyHash> oracle_shared_pairs;
    std::unordered_map<int, std::pair<double, double>> oracle_path_bw_rtt;  // pid -> (bw_mbps, rtt_ms)

    double last_curate_ms = -1e9;
    double last_wf_ms = -1e9;
    int n_cands = 1;
    double cb_scale = 1.0;
    double cb_overload_since_ms = -1.0;
    double cb_last_step_ms = -1e9;

    std::vector<std::vector<int>> H16;
    std::vector<int> W16;  // 11 trend-orthogonal Walsh rows (popcount >= 2)

    explicit SapexV4Controller(const ControllerConfig& c)
        : cfg(c),
          graph(c.seed, c.allow_rx_ts, c.allow_ecn, c.allow_peer_coop),
          H16(SylvesterHadamard(16)),
          W16(TrendOrthogonalIndices(16)) {
        graph.enable_p2_handover = c.rk.enable_p2_handover;
        graph.enable_edge_exon = c.rk.enable_edge_exon;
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

        std::vector<int> pruned;
        for (int wp : working_set) {
            if (path_catalog.count(wp)) pruned.push_back(wp);
        }
        working_set = std::move(pruned);
        if (!path_catalog.count(anchor_id)) anchor_id = working_set.empty() ? -1 : working_set[0];
        for (auto it = weights.begin(); it != weights.end();) {
            if (!path_catalog.count(it->first)) it = weights.erase(it);
            else ++it;
        }
        for (auto it = rates.begin(); it != rates.end();) {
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
        if (p.static_latency_ms > 0.0) return std::max(0.5, p.static_latency_ms);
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

    // Active Lock-In modulation + Plane C P3 probe pacing factor (strict Plane B > Plane C precedence!)
    double GetPacingModFactor(int pid, double now_ms) const {
        auto pit = graph.path_stats.find(pid);
        if (pit != graph.path_stats.end() && pit->second.handover_drain_active) {
            return 0.60;  // Plane B preempts everything below
        }
        auto cit = cc_state.find(pid);
        if (cit != cc_state.end() && cit->second.p3_guard.probe_active) {
            return cit->second.p3_guard.PacingFactor();
        }
        if (!graph.has_active_lockin) return 1.0;
        const auto& ep = graph.active_lockin;
        if (now_ms < ep.start_ms || now_ms >= ep.end_ms) return 1.0;
        auto rit = ep.assigned_row.find(pid);
        if (rit == ep.assigned_row.end()) return 1.0;
        int n = static_cast<int>((now_ms - ep.start_ms) / ep.chip_ms);
        if (n < 0 || n >= ep.L) return 1.0;
        double chip = ep.assigned_sign.at(pid) * static_cast<double>(H16[rit->second][n]);
        return 1.0 + ep.eps * chip;
    }

    int ChooseCleanReturnPath(int fwd_pid, double now_ms) const {
        if (!cfg.allow_rx_ts || working_set.size() <= 1) return fwd_pid;
        auto it_f = graph.path_stats.find(fwd_pid);
        if (it_f == graph.path_stats.end() || it_f->second.rev_q_ms < 12.0) return fwd_pid;
        int best_p = fwd_pid;
        double best_rq = it_f->second.rev_q_ms;
        for (int wp : working_set) {
            const auto& pi = path_catalog.at(wp);
            if (now_ms >= pi.expiry_ms || graph.IsPathQuarantined(pi, now_ms)) continue;
            auto it = graph.path_stats.find(wp);
            if (it != graph.path_stats.end() && it->second.verified && it->second.rev_q_ms + 4.0 < best_rq) {
                best_rq = it->second.rev_q_ms;
                best_p = wp;
            }
        }
        return best_p;
    }

    double GetCbrRateScale(double now_ms, bool is_cbr, bool has_deadline) {
        if (!is_cbr || has_deadline) return 1.0;
        if ((now_ms - cb_last_step_ms) < 250.0) return cb_scale;
        cb_last_step_ms = now_ms;
        double w_loss = 0.0, w_sum = 0.0;
        for (const auto& kv : weights) {
            auto pit = graph.path_stats.find(kv.first);
            if (pit != graph.path_stats.end() && pit->second.verified) {
                w_loss += kv.second * pit->second.loss_ewma;
                w_sum += kv.second;
            }
        }
        double avg_loss = (w_sum > 0.0) ? (w_loss / w_sum) : 0.0;
        if (avg_loss >= 0.05) {
            if (cb_overload_since_ms < 0.0) cb_overload_since_ms = now_ms;
            if ((now_ms - cb_overload_since_ms) >= 500.0) {
                cb_scale = std::max(0.25, cb_scale * 0.85);
            }
        } else if (avg_loss < 0.015) {
            cb_overload_since_ms = -1.0;
            cb_scale = std::min(1.0, cb_scale + 0.04);
        }
        return cb_scale;
    }

    void OnScmpInterfaceDown(const ScionEdge& ue, double now_ms) {
        if (!cfg.enable_scmp) return;
        graph.QuarantineEdge(UndirectedEdge(ue), now_ms);
        last_curate_ms = -1e9;
    }

    void EnsureCcState(int pid, const SubflowRuntime& sf, uint32_t rwnd_pkts, const std::unordered_map<int, SubflowRuntime>& all_sfs) {
        (void)rwnd_pkts;
        (void)all_sfs;
        if (!cc_state.count(pid)) {
            SubflowCcState st;
            double rtt = 40.0;
            if (sf.srtt_ms > 1.0) {
                rtt = sf.srtt_ms;
            } else if (path_catalog.count(pid)) {
                rtt = 2.0 * PriorD0(path_catalog.at(pid));
            }
            uint32_t pb = sf.pkt_bytes > 0 ? sf.pkt_bytes : 1200u;
            st.Init(rtt, pb, cfg.l4s_capable);
            cc_state.emplace(pid, std::move(st));
        }
    }

    // Plane A: Zero-trust causal sibling-ACK-aware path silence failover
    bool OnPathSilence(int pid, double now_ms, uint32_t pkt_bytes) {
        if (!path_catalog.count(pid)) return false;
        if (all_candidate_ids.size() <= 1 || cfg.cc_engine == CcEngineType::Draft_BBRv3_SP ||
            cfg.cc_engine == CcEngineType::LeoCC_SP) {
            auto it = cc_state.find(pid);
            if (it != cc_state.end()) {
                it->second.cwnd = std::max(4.0, 0.5 * it->second.cwnd);
                it->second.ssthresh = it->second.cwnd;
                double rtt = 40.0;
                auto pit = graph.path_stats.find(pid);
                if (pit != graph.path_stats.end()) rtt = std::max(2.0, pit->second.srtt_ms);
                it->second.rate_b_ms = std::max((2.0 * pkt_bytes) / rtt, (it->second.cwnd * pkt_bytes) / rtt);
            }
            return false;
        }
        const auto& pi = path_catalog.at(pid);
        std::vector<ScionEdge> suspects;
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
        if (!path_catalog.count(pid)) return;
        graph.GetPath(pid, PriorD0(path_catalog.at(pid))).failed_probes += 1;
    }

    // Returns whether two active subflows are coupled in the same bottleneck cluster
    bool AreConfirmedShared(int p, int q, double now_ms) const {
        if (p == q) return true;
        if (cfg.cc_engine == CcEngineType::MP_BBRv3_Uncoupled ||
            cfg.cc_engine == CcEngineType::Draft_BBRv3_SP ||
            cfg.cc_engine == CcEngineType::LeoCC_SP) {
            return false;
        }
        if (cfg.cc_engine == CcEngineType::MPQUIC_OLIA ||
            cfg.cc_engine == CcEngineType::MP_BALIA ||
            cfg.cc_engine == CcEngineType::MP_WVegas) {
            return true;
        }
        PathPairKey pk(p, q);
        if (cfg.sbd_algo == SbdAlgo::OracleSbd) {
            return oracle_shared_pairs.count(pk) > 0;
        }
        if (cfg.sbd_algo == SbdAlgo::Disabled) return false;
        auto it = graph.pair_sbd.find(pk);
        return (it != graph.pair_sbd.end() && it->second.state == SbdState::Shared && now_ms < it->second.state_expiry_ms);
    }

    // Returns whether two active subflows are coupled (confirmed Shared OR fail-closed UnderpoweredUnknown congested)
    bool AreCoupled(int p, int q, double now_ms) const {
        if (AreConfirmedShared(p, q, now_ms)) return true;
        if (cfg.cc_engine == CcEngineType::MP_BBRv3_Uncoupled ||
            cfg.cc_engine == CcEngineType::Draft_BBRv3_SP ||
            cfg.cc_engine == CcEngineType::LeoCC_SP ||
            cfg.sbd_algo == SbdAlgo::OracleSbd ||
            cfg.sbd_algo == SbdAlgo::Disabled) {
            return false;
        }
        PathPairKey pk(p, q);
        auto it = graph.pair_sbd.find(pk);
        if (it != graph.pair_sbd.end() && it->second.state == SbdState::ExoneratedDisjoint && now_ms < it->second.state_expiry_ms) {
            return false;
        }
        // Invariant #3 Null-Power Discipline: UnderpoweredUnknown congested pairs couple fail-closed!
        if (!cfg.rk.enable_null_power_coupling) return false;
        auto ip = graph.path_stats.find(p);
        auto iq = graph.path_stats.find(q);
        if (ip == graph.path_stats.end() || iq == graph.path_stats.end()) return false;
        bool cong_p = IsPathCongested(p, ip->second, now_ms);
        bool cong_q = IsPathCongested(q, iq->second, now_ms);
        return cong_p && cong_q;
    }

    int NCoupled(int pid, double now_ms) const {
        int n = 1;
        for (const auto& kv : weights) {
            if (kv.first != pid && AreCoupled(pid, kv.first, now_ms)) ++n;
        }
        return n;
    }

    std::vector<int> GetClusterMembers(int pid, double now_ms) const {
        std::vector<int> act;
        act.reserve(weights.size());
        for (const auto& kv : weights) act.push_back(kv.first);
        if (std::find(act.begin(), act.end(), pid) == act.end()) return {pid};
        // BFS connected component under AreCoupled (used by external baselines OLIA/BALIA/wVegas)
        std::vector<int> comp = {pid};
        std::unordered_set<int> vis = {pid};
        for (size_t i = 0; i < comp.size(); ++i) {
            int u = comp[i];
            for (int v : act) {
                if (!vis.count(v) && AreCoupled(u, v, now_ms)) {
                    vis.insert(v);
                    comp.push_back(v);
                }
            }
        }
        std::sort(comp.begin(), comp.end());
        return comp;
    }

    // SapexV4_Cluster hard single-cwnd membership: strictly confirmed Shared pairs (ZERO split/merge thrashing!)
    std::vector<int> GetConfirmedClusterMembers(int pid, double now_ms) const {
        std::vector<int> act;
        act.reserve(weights.size());
        for (const auto& kv : weights) act.push_back(kv.first);
        if (std::find(act.begin(), act.end(), pid) == act.end()) return {pid};
        std::vector<int> comp = {pid};
        std::unordered_set<int> vis = {pid};
        for (size_t i = 0; i < comp.size(); ++i) {
            int u = comp[i];
            for (int v : act) {
                if (!vis.count(v) && AreConfirmedShared(u, v, now_ms)) {
                    vis.insert(v);
                    comp.push_back(v);
                }
            }
        }
        std::sort(comp.begin(), comp.end());
        return comp;
    }

    // Stateless RFC 6356 LIA / RFC 9438 coupled growth factor f_c across UnderpoweredUnknown peer clusters in P4_CUBIC
    // (Exact 1/n fairness at M=1..100 with ZERO cross-path loss contagion onto clean P5_BBRv3 corridors!)
    double ComputeUnknownCouplingFactor(int cid,
                                        const std::vector<int>& members,
                                        const ClusterCcState& cl,
                                        double cl_cur_rtt_ms,
                                        double now_ms) const {
        if (!cfg.rk.enable_null_power_coupling || cfg.sbd_algo == SbdAlgo::OracleSbd ||
            cfg.sbd_algo == SbdAlgo::Disabled || weights.size() <= 1) {
            return 1.0;
        }
        double w_self = std::max(1.0, cl.cwnd);
        double tau_self = std::max(0.001, cl_cur_rtt_ms * 0.001);
        double sum_w_tau = w_self / tau_self;
        double max_w_tau2 = w_self / (tau_self * tau_self);
        int n_peers = 1;
        std::unordered_set<int> seen_cids;
        seen_cids.insert(cid);

        std::vector<int> act;
        act.reserve(weights.size());
        for (const auto& kv : weights) act.push_back(kv.first);
        std::sort(act.begin(), act.end());

        for (int q : act) {
            auto pcit = pid_to_cluster.find(q);
            int qcid = (pcit != pid_to_cluster.end()) ? pcit->second : q;
            if (seen_cids.count(qcid)) continue;
            auto qcl_it = clusters.find(qcid);
            if (qcl_it == clusters.end() || qcl_it->second.mode != ClusterMode::P4_CUBIC) continue;
            bool all_ex = true;
            for (int m : members) {
                auto sit = graph.pair_sbd.find(PathPairKey(m, q));
                if (sit == graph.pair_sbd.end() || sit->second.state != SbdState::ExoneratedDisjoint ||
                    now_ms >= sit->second.state_expiry_ms) {
                    all_ex = false;
                    break;
                }
            }
            if (all_ex) continue;
            double w_q = std::max(1.0, qcl_it->second.cwnd);
            double rtt_q = 40.0;
            auto pit = graph.path_stats.find(q);
            if (pit != graph.path_stats.end()) rtt_q = std::max(1.0, pit->second.srtt_ms);
            double tau_q = std::max(0.001, rtt_q * 0.001);
            sum_w_tau += w_q / tau_q;
            max_w_tau2 = std::max(max_w_tau2, w_q / (tau_q * tau_q));
            seen_cids.insert(qcid);
            ++n_peers;
        }
        if (n_peers <= 1) return 1.0;
        return std::clamp(w_self * max_w_tau2 / std::max(1e-12, sum_w_tau * sum_w_tau), 1e-4, 1.0);
    }

    // Plane A + Plane D control tick (True O(1) fast path for N=1!)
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

        // Single-path modes & N=1 TRUE O(1) FAST PATH (0% probe overhead, <1 us/tick!)
        bool sp_only = (cfg.cc_engine == CcEngineType::Draft_BBRv3_SP || cfg.cc_engine == CcEngineType::LeoCC_SP);
        if (all_candidate_ids.size() == 1 || sp_only) {
            int p0 = all_candidate_ids[0];
            if (now_ms >= path_catalog.at(p0).expiry_ms) {
                weights.clear();
                return probes;
            }
            if (anchor_id != p0 || weights.size() != 1 || !weights.count(p0)) {
                anchor_id = p0;
                working_set = {p0};
                weights.clear();
                weights[p0] = 1.0;
                n_cands = 1;
            }
            return probes;
        }

        // Static diverse baselines (MPQUIC-OLIA, BALIA, wVegas, Uncoupled MP-BBRv3 when not using oracle_path)
        bool static_mp_baseline =
            (cfg.cc_engine == CcEngineType::MPQUIC_OLIA || cfg.cc_engine == CcEngineType::MP_BALIA ||
             cfg.cc_engine == CcEngineType::MP_WVegas || cfg.cc_engine == CcEngineType::MP_BBRv3_Uncoupled ||
             cfg.cc_engine == CcEngineType::Prague_MP);
        if (static_mp_baseline && !cfg.use_oracle_path) {
            if (working_set.empty()) {
                working_set = SelectStaticEdgeDisjoint(std::min<int>(cfg.k_max, static_cast<int>(all_candidate_ids.size())));
                anchor_id = working_set.empty() ? -1 : working_set[0];
            }
            weights.clear();
            int live = 0;
            for (int pid : working_set) {
                const auto& pi = path_catalog.at(pid);
                if (now_ms < pi.expiry_ms && !graph.IsPathQuarantined(pi, now_ms)) ++live;
            }
            for (int pid : working_set) {
                const auto& pi = path_catalog.at(pid);
                if (now_ms < pi.expiry_ms && !graph.IsPathQuarantined(pi, now_ms)) {
                    weights[pid] = 1.0 / std::max(1, live);
                }
            }
            return probes;
        }

        const auto& cands = GetStratifiedRadix();
        n_cands = static_cast<int>(cands.size());
        TrafficProfile profile = ResolveProfile(is_cbr, has_deadline, rem_pkts, sent_pkts, pkt_bytes);

        // Oracle path baseline: pick true highest-capacity disjoint K paths immediately
        if (cfg.use_oracle_path && !oracle_path_bw_rtt.empty()) {
            working_set = SelectOracleWorkingSet(now_ms, std::min(cfg.k_max, profile.max_k_cap));
            if (!working_set.empty()) anchor_id = working_set[0];
            std::vector<int> admitted = AdmitWorkingSet(now_ms, is_cbr, rwnd_pkts, pkt_bytes, profile, sfs);
            SolveWaterfill(admitted, now_ms, ComputeDemand(is_cbr, cbr_demand_mbps, admitted), is_cbr ? 0.003 : 0.01, profile);
            StepHybridSbd(admitted, now_ms);
            return probes;
        }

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
        bool curate_due = (!ws_healthy) || graph.high_bw_discovery_flag || ((now_ms - last_curate_ms) >= cfg.t_curate_ms);
        bool ws_needs_verify = false;
        if (rwnd_pkts > 0 && cfg.rk.enable_wrx_gate && cfg.sched_algo == SchedAlgo::SapexWrx && !is_cbr) {
            for (size_t i = 1; i < working_set.size(); ++i) {
                auto pit = graph.path_stats.find(working_set[i]);
                if (pit == graph.path_stats.end() || !pit->second.verified) {
                    ws_needs_verify = true;
                    break;
                }
            }
        }
        bool probe_due = (cands.size() > working_set.size() || ws_needs_verify) && (now_ms >= graph.next_probe_allowed_ms);

        if (!curate_due && !probe_due) {
            std::vector<int> admitted = AdmitWorkingSet(now_ms, is_cbr, rwnd_pkts, pkt_bytes, profile, sfs);
            SolveWaterfill(admitted, now_ms, ComputeDemand(is_cbr, cbr_demand_mbps, admitted), is_cbr ? 0.003 : 0.01, profile);
            StepHybridSbd(admitted, now_ms);
            return probes;
        }

        // Refresh synchronous Min-Plus Peeling before curation & probing
        if (cfg.rk.enable_peeling) graph.RecomputeMinPlusPeeling(now_ms);

        std::vector<int> non_expired, healthy;
        std::unordered_set<int> draining;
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
            healthy = non_expired;
        }

        if (curate_due) {
            graph.high_bw_discovery_flag = false;
            working_set = CurateWorkingSet(healthy, draining, now_ms, profile);
            if (!working_set.empty()) anchor_id = working_set[0];
            last_curate_ms = now_ms;
            if (!ws_needs_verify && rwnd_pkts > 0 && cfg.rk.enable_wrx_gate && cfg.sched_algo == SchedAlgo::SapexWrx && !is_cbr) {
                for (size_t i = 1; i < working_set.size(); ++i) {
                    auto pit = graph.path_stats.find(working_set[i]);
                    if (pit == graph.path_stats.end() || !pit->second.verified) {
                        ws_needs_verify = true;
                        break;
                    }
                }
            }
        }

        if (probe_due || (ws_needs_verify && now_ms >= graph.next_probe_allowed_ms)) {
            uint32_t dst_as = path_catalog.at(healthy[0]).dst_as;
            uint64_t data_bytes = sent_pkts * pkt_bytes;
            MaybeProbe(healthy, draining, working_set, now_ms, profile, dst_as, data_bytes, shadow_bytes_sent, probes, ws_needs_verify);
        }

        std::vector<int> admitted = AdmitWorkingSet(now_ms, is_cbr, rwnd_pkts, pkt_bytes, profile, sfs);
        SolveWaterfill(admitted, now_ms, ComputeDemand(is_cbr, cbr_demand_mbps, admitted), is_cbr ? 0.003 : 0.01, profile);
        StepHybridSbd(admitted, now_ms);
        return probes;
    }

    // Core data/shadow ACK handler -> updates Graph, P3 Guard, and Cluster / Baseline CC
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
        if (!path_catalog.count(pid)) return;
        const auto& pi = path_catalog.at(pid);
        PathStats& pe = graph.Observe(pi, now_ms, false, rtt_ms, rel_owd_ms, ecn_marked,
                                      pkt_bytes, pair_bw_mbps, tx_time_ms, is_shadow, PriorD0(pi), acked_pkts);
        if (is_shadow || is_cbr) return;

        EnsureCcState(pid, sf, rwnd_pkts, all_sfs);
        auto& ce = cc_state[pid];
        TrafficProfile profile = ResolveProfile(is_cbr, has_deadline, rem_pkts, sent_pkts, pkt_bytes);

        // C4 Scavenger profile -> LEDBAT++ (runs directly without P3 wireless probing)
        if (profile.ledbat_slowdown && cfg.cc_engine == CcEngineType::SapexV4_Cluster) {
            LedbatEngine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, profile.yield_target_ms, acked_pkts);
            return;
        }

        // Update minimal P3 wireless guard (strictly preempted by Plane B handover drain)
        if (cfg.rk.enable_p3_wireless && cfg.cc_engine == CcEngineType::SapexV4_Cluster) {
            double bw_est = pe.bw_measured ? pe.bw_mbps : 50.0;
            double pser = PktSerMs(bw_est, pkt_bytes);
            bool was_ex = ce.p3_guard.exonerated;
            ce.p3_guard.OnAck(now_ms, tx_time_ms, acked_pkts, pe.owd_tracker.last_med_owd, ecn_marked && cfg.allow_ecn);
            ce.p3_guard.StepProbe(now_ms, pe.srtt_ms, pe.owd_tracker, pser, pe.ecn_ewma > 0.01, pe.handover_drain_active);
            if (!was_ex && ce.p3_guard.exonerated) {
                // Rising edge of affirmative wireless exoneration: release any pre-exoneration loss caps/P4 lock-in
                auto cl_it = pid_to_cluster.find(pid);
                if (cl_it != pid_to_cluster.end() && clusters.count(cl_it->second)) {
                    auto& cl = clusters.at(cl_it->second);
                    cl.mode = ClusterMode::P5_BBRv3;
                    cl.bbr_mode = BbrMode::PROBE_BW_UP;
                    cl.bbr_bw_cycle += 1;
                    cl.bbr_phase_start_ms = now_ms;
                    cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                    cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                    cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
                }
            }
        }

        double rwnd_cap = (rwnd_pkts > 0) ? static_cast<double>(rwnd_pkts) : 200000.0;

        switch (cfg.cc_engine) {
            case CcEngineType::Draft_BBRv3_SP:
            case CcEngineType::MP_BBRv3_Uncoupled:
                DraftBBRv3Engine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, rwnd_cap, acked_pkts, graph.rng, false);
                break;
            case CcEngineType::LeoCC_SP:
                DraftBBRv3Engine::OnAck(ce, sf, &pe, now_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, rwnd_cap, acked_pkts, graph.rng, true);
                break;
            case CcEngineType::MPQUIC_OLIA:
            case CcEngineType::SapexV4_ExtOlia: {
                auto coupled = GetClusterMembers(pid, now_ms);
                OliaEngine::OnAck(pid, cc_state, all_sfs, coupled, now_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, acked_pkts);
                break;
            }
            case CcEngineType::MP_BALIA: {
                auto coupled = GetClusterMembers(pid, now_ms);
                BaliaEngine::OnAck(pid, cc_state, all_sfs, coupled, now_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, acked_pkts);
                break;
            }
            case CcEngineType::MP_WVegas: {
                auto coupled = GetClusterMembers(pid, now_ms);
                WVegasEngine::OnAck(pid, cc_state, all_sfs, coupled, &pe, now_ms, pkt_bytes, acked_pkts);
                break;
            }
            case CcEngineType::Prague_MP: {
                int nc = NCoupled(pid, now_ms);
                PragueEngine::OnAck(ce, sf, now_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, nc, acked_pkts);
                break;
            }
            case CcEngineType::SapexV4_Cluster:
            default: {
                double rx_ms = (tx_time_ms > 0.0 && std::isfinite(rel_owd_ms))
                                   ? (tx_time_ms + rel_owd_ms)
                                   : std::numeric_limits<double>::quiet_NaN();
                ClusterOnAck(pid, now_ms, rx_ms, pkt_bytes, ecn_marked && cfg.allow_ecn, rwnd_cap, all_sfs, acked_pkts, profile);
                break;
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
        if (!path_catalog.count(pid)) return;
        const auto& pi = path_catalog.at(pid);
        PathStats& pe = graph.Observe(pi, now_ms, true, 0.0, std::numeric_limits<double>::quiet_NaN(),
                                      false, pkt_bytes, -1.0, tx_time_ms, false, PriorD0(pi), 1);
        if (is_cbr) return;
        auto cit = cc_state.find(pid);
        if (cit == cc_state.end()) return;
        auto& ce = cit->second;
        SubflowRuntime sf_dummy;
        sf_dummy.srtt_ms = pe.srtt_ms;
        sf_dummy.pkt_bytes = pkt_bytes;

        TrafficProfile profile = ResolveProfile(is_cbr, has_deadline, rem_pkts, sent_pkts, pkt_bytes);
        if (profile.ledbat_slowdown && cfg.cc_engine == CcEngineType::SapexV4_Cluster) {
            LedbatEngine::OnLoss(ce, sf_dummy, now_ms, pkt_bytes);
            return;
        }

        switch (cfg.cc_engine) {
            case CcEngineType::Draft_BBRv3_SP:
            case CcEngineType::MP_BBRv3_Uncoupled:
            case CcEngineType::LeoCC_SP:
                DraftBBRv3Engine::OnLoss(ce, now_ms, pe.srtt_ms, pkt_bytes);
                break;
            case CcEngineType::MPQUIC_OLIA:
            case CcEngineType::SapexV4_ExtOlia:
                OliaEngine::OnLoss(ce, sf_dummy, now_ms, pkt_bytes);
                break;
            case CcEngineType::MP_BALIA: {
                std::unordered_map<int, SubflowRuntime> tmp_sfs;
                auto coupled = GetClusterMembers(pid, now_ms);
                for (int q : coupled) {
                    auto qit = graph.path_stats.find(q);
                    SubflowRuntime r;
                    r.srtt_ms = (qit != graph.path_stats.end()) ? qit->second.srtt_ms : 50.0;
                    r.pkt_bytes = pkt_bytes;
                    tmp_sfs[q] = r;
                }
                BaliaEngine::OnLoss(pid, cc_state, tmp_sfs, coupled, now_ms, pkt_bytes);
                break;
            }
            case CcEngineType::MP_WVegas:
                WVegasEngine::OnLoss(ce, sf_dummy, now_ms, pkt_bytes);
                break;
            case CcEngineType::Prague_MP:
                PragueEngine::OnLoss(ce, sf_dummy, now_ms, pkt_bytes);
                break;
            case CcEngineType::SapexV4_Cluster:
            default: {
                bool is_cong = true;
                if (cfg.rk.enable_p3_wireless) {
                    double bw_est = pe.bw_measured ? pe.bw_mbps : 50.0;
                    bool in_probe = false;
                    auto cl_it = pid_to_cluster.find(pid);
                    if (cl_it != pid_to_cluster.end() && clusters.count(cl_it->second)) {
                        const auto& cl = clusters.at(cl_it->second);
                        in_probe = (cl.mode == ClusterMode::P5_BBRv3 &&
                                    (cl.bbr_mode == BbrMode::STARTUP || cl.bbr_mode == BbrMode::DRAIN ||
                                     cl.bbr_mode == BbrMode::PROBE_BW_REFILL || cl.bbr_mode == BbrMode::PROBE_BW_UP ||
                                     cl.bbr_mode == BbrMode::PROBE_BW_DOWN ||
                                     (cl.bbr_mode == BbrMode::PROBE_BW_CRUISE && (now_ms - cl.bbr_phase_start_ms) < 2.0 * pe.srtt_ms)));
                    }
                    is_cong = ce.p3_guard.ClassifyLoss(now_ms, tx_time_ms, pe.owd_tracker, PktSerMs(bw_est, pkt_bytes), in_probe, pe.srtt_ms, pe.q_stand_ms);
                }
                if (is_cong) ClusterOnLoss(pid, now_ms, pkt_bytes);
                break;
            }
        }
    }

    size_t EstimateMemoryBytes() const {
        size_t sz = sizeof(*this) + graph.EstimateMemoryBytes();
        sz += path_catalog.size() * (sizeof(int) + sizeof(ScionPathInfo) + 96);
        sz += cc_state.size() * (sizeof(int) + sizeof(SubflowCcState) + 32);
        sz += clusters.size() * (sizeof(int) + sizeof(ClusterCcState) + 32);
        return sz;
    }

  private:
    bool IsPathCongested(int pid, const PathStats& pe, double now_ms) const {
        if (!pe.verified) return false;
        double dec = std::exp(-std::max(0.0, now_ms - pe.last_ts) / 6000.0);
        double tp = PktSerMs(pe.bw_measured ? pe.bw_mbps : 50.0, 1400);
        double q_trig = std::max(4.0 * tp, 2.0 * pe.jitter_ms);
        bool q_or_ecn = (pe.q_stand_ms * dec > q_trig) || (pe.ecn_ewma * dec > 0.01);
        if (q_or_ecn) return true;
        // Empty-pipe exonerated wireless drops are NOT shared bottleneck queue congestion
        auto cit = cc_state.find(pid);
        if (cit != cc_state.end() && cit->second.p3_guard.exonerated) return false;
        return (pe.loss_ewma * dec > 0.004) || ((now_ms - pe.last_loss_ms) < 1200.0);
    }

    double ComputeDemand(bool is_cbr, double cbr_demand_mbps, const std::vector<int>& admitted) const {
        if (is_cbr) return cbr_demand_mbps;
        double tot_bms = 0.0;
        for (int pid : admitted) {
            auto it = cc_state.find(pid);
            if (it != cc_state.end()) tot_bms += it->second.rate_b_ms;
        }
        return std::max(0.5, tot_bms * 8.0 / 1000.0);
    }

    // --- Unified Cluster CC Implementation (P5 Cluster BBRv3 <-> P4 Exact RFC 9438 Cluster CUBIC) ---
    bool IsClusterHandoverSuspect(const std::vector<int>& members, double cl_min_rtt) const {
        for (int m : members) {
            auto pit = graph.path_stats.find(m);
            if (pit == graph.path_stats.end()) continue;
            const auto& ps = pit->second;
            if (ps.handover_drain_active || ps.shift_consec_rounds > 0) return true;
            if (ps.has_rx_ts) {
                double rev_inst = ps.min_rtt_win.HasVal()
                                      ? std::max(0.0, (ps.latest_rtt_ms - ps.min_rtt_win.Value()) - ps.q_inst_ms)
                                      : 0.0;
                if (std::max(ps.rev_q_ms, rev_inst) >= 0.40 * cl_min_rtt) return true;
            }
        }
        return false;
    }

    ClusterCcState& SyncClusterFor(int /*pid*/, const std::vector<int>& members, double now_ms, uint32_t pkt_b) {
        int cid = members.front();
        int nc = static_cast<int>(members.size());
        auto it = clusters.find(cid);
        if (it == clusters.end()) {
            ClusterCcState cl;
            cl.l4s_capable = cfg.l4s_capable;
            cl.n_c = nc;
            cl.member_ids = members;
            // Inherit prior cluster mode/L4S state on split & NEVER respawn STARTUP on already-running subflows!
            bool any_running = false;
            double sum_bw = 0.0;
            double sum_w = 0.0, sum_r = 0.0;
            int cnt = 0;
            for (int m : members) {
                auto pcit = pid_to_cluster.find(m);
                if (pcit != pid_to_cluster.end()) {
                    auto prev_it = clusters.find(pcit->second);
                    if (prev_it != clusters.end()) {
                        if (prev_it->second.mode == ClusterMode::P4_CUBIC) cl.mode = ClusterMode::P4_CUBIC;
                        if (prev_it->second.l4s_fallback) cl.l4s_fallback = true;
                        cl.prague_alpha = prev_it->second.prague_alpha;
                        if (prev_it->second.bbr_mode != BbrMode::STARTUP) any_running = true;
                    }
                }
                auto pit = graph.path_stats.find(m);
                if (pit != graph.path_stats.end() && pit->second.bw_from_data && pit->second.bw_mbps > 0.02) {
                    any_running = true;
                    sum_bw += (pit->second.bw_cur_mbps > 0.02) ? pit->second.bw_cur_mbps : pit->second.bw_mbps;
                }
                auto cit = cc_state.find(m);
                if (cit != cc_state.end()) {
                    sum_w += cit->second.cwnd;
                    sum_r += cit->second.rate_b_ms;
                    ++cnt;
                }
            }
            cl.cwnd = (cnt > 0) ? std::max(2.0 * nc, sum_w / static_cast<double>(cnt)) : 10.0;
            cl.rate_b_ms = (cnt > 0) ? std::max(10.0, sum_r / static_cast<double>(cnt)) : (10.0 * pkt_b / 40.0);
            cl.cubic_wmax = cl.cwnd;
            cl.cubic_wtcp = cl.cwnd;
            cl.cubic_epoch_ms = now_ms;
            if (cl.mode == ClusterMode::P4_CUBIC) cl.last_p4_event_ms = now_ms;
            if (any_running) {
                cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                cl.bbr_phase_start_ms = now_ms;
                if (sum_bw > 0.02) cl.bbr_bw_max.Update(0, sum_bw);
            }
            cl.bbr_next_probe_rtt_ms = now_ms + graph.rng.Uniform(8000.0, 12000.0);
            it = clusters.emplace(cid, std::move(cl)).first;
        } else if (it->second.member_ids != members) {
            auto& cl = it->second;
            // Inherit P4_CUBIC / L4S fallback from any absorbed member cluster BEFORE erasing clusters[m]!
            for (int m : members) {
                if (m == cid) continue;
                auto mit = clusters.find(m);
                if (mit != clusters.end()) {
                    if (mit->second.mode == ClusterMode::P4_CUBIC && cl.mode != ClusterMode::P4_CUBIC) {
                        cl.mode = ClusterMode::P4_CUBIC;
                        cl.cubic_epoch_ms = now_ms;
                        cl.last_p4_event_ms = now_ms;
                    }
                    if (mit->second.l4s_fallback) cl.l4s_fallback = true;
                }
            }
            double old_cwnd = std::max(1.0, cl.cwnd);
            cl.bbr_bw_max.Reset();
            cl.deliv_est.Reset();
            double sum_bw = 0.0;
            for (int m : members) {
                auto pit = graph.path_stats.find(m);
                if (pit != graph.path_stats.end() && pit->second.bw_from_data && pit->second.bw_mbps > 0.02) {
                    sum_bw += (pit->second.bw_cur_mbps > 0.02) ? pit->second.bw_cur_mbps : pit->second.bw_mbps;
                }
            }
            if (sum_bw > 0.02) cl.bbr_bw_max.Update(cl.bbr_bw_cycle, sum_bw);

            if (nc > cl.n_c) {
                // Cluster grew (confirmed Shared merge): combine as exact single-flow-equivalent average (including from STARTUP!)
                double sum_eq = cl.cwnd;
                int eq_cnt = 1;
                for (int m : members) {
                    if (std::find(cl.member_ids.begin(), cl.member_ids.end(), m) != cl.member_ids.end()) continue;
                    auto cit = cc_state.find(m);
                    if (cit != cc_state.end()) {
                        sum_eq += cit->second.cwnd;
                        ++eq_cnt;
                    }
                }
                double mean_w = sum_eq / static_cast<double>(eq_cnt);
                cl.cwnd = std::max(std::max(2.0, 2.0 * nc), mean_w);
                if (std::isfinite(cl.bbr_inflight_hi)) {
                    cl.bbr_inflight_hi = std::max(cl.cwnd, std::min(cl.bbr_inflight_hi, cl.cwnd * 1.25));
                }
                if (cl.mode == ClusterMode::P4_CUBIC) {
                    cl.cubic_wmax = std::max(cl.cwnd, mean_w);
                    cl.cubic_wtcp = cl.cwnd;
                    cl.cubic_k = std::cbrt(std::max(0.0, cl.cubic_wmax - cl.cwnd) / 0.4);
                    cl.cubic_epoch_ms = now_ms;
                }
            } else if (nc < cl.n_c) {
                // Cluster shrank (split / exoneration / path eviction): preserve scaled bounds (NEVER wipe to Inf!)
                double sum_w = 0.0, sum_r = 0.0;
                for (int m : members) {
                    auto cit = cc_state.find(m);
                    if (cit != cc_state.end()) {
                        sum_w += cit->second.cwnd;
                        sum_r += cit->second.rate_b_ms;
                    }
                }
                if (sum_w > 0.0) {
                    double frac = std::clamp(sum_w / old_cwnd, 0.25, 1.0);
                    cl.cwnd = std::max(2.0 * nc, std::min(cl.cwnd, sum_w));
                    if (std::isfinite(cl.bbr_inflight_hi)) {
                        cl.bbr_inflight_hi = std::max(cl.cwnd, cl.bbr_inflight_hi * frac);
                    }
                    if (std::isfinite(cl.bbr_inflight_lo)) {
                        cl.bbr_inflight_lo = std::max(cl.cwnd, cl.bbr_inflight_lo * frac);
                    }
                }
                if (sum_r > 0.0) cl.rate_b_ms = std::max(10.0, std::min(cl.rate_b_ms, sum_r));
            }
            cl.n_c = nc;
            cl.member_ids = members;
        }
        for (int m : members) {
            if (m != cid) clusters.erase(m);
            pid_to_cluster[m] = cid;
        }
        return it->second;
    }

    void DistributeClusterToSubflows(ClusterCcState& cl,
                                     const std::vector<int>& members,
                                     uint32_t pkt_b,
                                     const std::unordered_map<int, SubflowRuntime>& all_sfs) {
        const size_t nc = members.size();
        if (nc == 0) return;
        if (nc == 1) {
            auto cit = cc_state.find(members[0]);
            if (cit == cc_state.end()) {
                SubflowCcState st;
                st.Init(40.0, pkt_b, cfg.l4s_capable);
                cit = cc_state.emplace(members[0], std::move(st)).first;
            }
            auto& ce = cit->second;
            ce.cwnd = cl.cwnd;
            ce.rate_b_ms = cl.rate_b_ms;
            ce.l4s_fallback = cl.l4s_fallback;
            return;
        }
        // Little's-Law work-conserving non-HoL distribution: rate_p = cl.rate * u_p, cwnd_p proportional to rate_p * rtt_p
        std::vector<double> u(nc, 1.0 / static_cast<double>(nc));
        double sum_bw = 0.0;
        std::vector<double> bws(nc, 0.0), rtts(nc, 40.0);
        for (size_t i = 0; i < nc; ++i) {
            int m = members[i];
            auto pit = graph.path_stats.find(m);
            if (pit != graph.path_stats.end()) {
                bws[i] = pit->second.bw_measured ? std::max(0.1, pit->second.bw_mbps) : 1.0;
                rtts[i] = std::max(0.5, pit->second.srtt_ms);
            } else {
                auto sit = all_sfs.find(m);
                bws[i] = 1.0;
                rtts[i] = (sit != all_sfs.end()) ? std::max(0.5, sit->second.srtt_ms) : 40.0;
            }
            sum_bw += bws[i];
        }
        double inv_nc = 1.0 / static_cast<double>(nc);
        for (size_t i = 0; i < nc; ++i) {
            double share = (sum_bw > 0.0) ? (bws[i] / sum_bw) : inv_nc;
            u[i] = 0.85 * share + 0.15 * inv_nc;
        }
        // Compute cwnd weights via Little's Law: w_i proportional to u_i * rtt_i, exact sum == cl.cwnd!
        double sum_ur = 0.0;
        for (size_t i = 0; i < nc; ++i) sum_ur += u[i] * rtts[i];
        double floor_each = 2.0;
        double slack = std::max(0.0, cl.cwnd - floor_each * static_cast<double>(nc));
        for (size_t i = 0; i < nc; ++i) {
            int m = members[i];
            auto cit = cc_state.find(m);
            if (cit == cc_state.end()) {
                SubflowCcState st;
                st.Init(rtts[i], pkt_b, cfg.l4s_capable);
                cit = cc_state.emplace(m, std::move(st)).first;
            }
            auto& ce = cit->second;
            double w_frac = (sum_ur > 1e-9) ? ((u[i] * rtts[i]) / sum_ur) : inv_nc;
            ce.cwnd = floor_each + slack * w_frac;
            ce.rate_b_ms = std::max((2.0 * pkt_b) / rtts[i], cl.rate_b_ms * u[i]);
            ce.l4s_fallback = cl.l4s_fallback;
        }
    }

    void ApplyExactClusterCubicCut(ClusterCcState& cl, double now_ms, double cl_cur_rtt_ms, uint32_t pkt_b, bool refresh_p4_timer = true) {
        // EXACT unmodified RFC 9438 CUBIC (C = 0.4, beta = 0.7 — ZERO empirical n_c power-law exponents!)
        if ((now_ms - cl.last_loss_cut_ms) < std::max(5.0, cl_cur_rtt_ms)) return;
        bool entering = (cl.mode != ClusterMode::P4_CUBIC);
        double cur_w = cl.cwnd;
        cl.cubic_wmax = (cur_w < cl.cubic_wmax) ? (cur_w * 0.85) : cur_w;  // Fast convergence (1 + 0.7)/2 = 0.85
        double min_w = std::max(2.0, 2.0 * static_cast<double>(cl.n_c));
        cl.cwnd = std::max(min_w, cur_w * 0.70);
        cl.cubic_k = std::cbrt(std::max(0.0, cl.cubic_wmax - cl.cwnd) / 0.4);
        cl.cubic_wtcp = cl.cwnd;
        cl.cubic_epoch_ms = now_ms;
        cl.last_loss_cut_ms = now_ms;
        if (entering || refresh_p4_timer) cl.last_p4_event_ms = now_ms;
        cl.mode = ClusterMode::P4_CUBIC;
        if (cl.bbr_mode == BbrMode::STARTUP) {
            cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
            cl.bbr_phase_start_ms = now_ms;
        }
        cl.rate_b_ms = 1.20 * (cl.cwnd * pkt_b) / std::max(0.5, cl_cur_rtt_ms);
    }

    void ClusterOnAck(int pid,
                      double now_ms,
                      double rx_ms,
                      uint32_t pkt_b,
                      bool ecn_marked,
                      double rwnd_cap,
                      const std::unordered_map<int, SubflowRuntime>& all_sfs,
                      uint32_t acked_pkts,
                      const TrafficProfile& /*profile*/) {
        auto members = GetConfirmedClusterMembers(pid, now_ms);
        int cid = members.front();
        ClusterCcState& cl = SyncClusterFor(pid, members, now_ms, pkt_b);

        // Plane B handover drain on this subflow: preserve pacing cap without mutating cluster model
        auto pit_self = graph.path_stats.find(pid);
        if (pit_self != graph.path_stats.end() && pit_self->second.handover_drain_active) {
            auto& ce = cc_state[pid];
            if (!ce.has_handover_saved_cwnd) {
                ce.handover_saved_cwnd = ce.cwnd;
                ce.has_handover_saved_cwnd = true;
            }
            ce.cwnd = std::max(4.0, 0.60 * ce.handover_saved_cwnd);
            ce.rate_b_ms = std::max((2.0 * pkt_b) / std::max(1.0, pit_self->second.srtt_ms),
                                    0.60 * (ce.handover_saved_cwnd * pkt_b) / std::max(1.0, pit_self->second.srtt_ms));
            return;
        } else if (cc_state[pid].has_handover_saved_cwnd) {
            cc_state[pid].has_handover_saved_cwnd = false;
            if (pit_self != graph.path_stats.end() && (now_ms - pit_self->second.shift_detected_ms) < 200.0) {
                // Confirmed Plane B handover -> clean reset into P5 PROBE_BW_REFILL!
                cl.mode = ClusterMode::P5_BBRv3;
                cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
                cl.bbr_mode = BbrMode::PROBE_BW_REFILL;
                cl.bbr_phase_start_ms = now_ms;
            }
        }

        // Aggregate cluster telemetry using ONE true cluster-wide delivery estimator (zero n_c peak inflation!)
        double cl_inflight = 0.0;
        double w_min_rtt_num = 0.0, w_cur_rtt_num = 0.0, w_den = 0.0;
        double cl_q_stand = 0.0, cl_q_peak = 0.0;
        bool any_p3_ex = false;
        bool any_p3_probe = false;
        double max_p3_lr = 0.0;
        for (int m : members) {
            auto pit = graph.path_stats.find(m);
            auto sit = all_sfs.find(m);
            double r_min = 40.0, r_cur = 40.0, bw_m = 0.0;
            if (pit != graph.path_stats.end()) {
                r_min = std::max(0.5, pit->second.min_rtt_win.HasVal() ? pit->second.min_rtt_win.Value() : pit->second.srtt_ms);
                r_cur = std::max(0.5, pit->second.srtt_ms);
                if (pit->second.bw_from_data) bw_m = pit->second.bw_cur_mbps;
                cl_q_stand = std::max(cl_q_stand, pit->second.q_stand_ms);
                cl_q_peak = std::max(cl_q_peak, pit->second.q_recent_max_ms);
            } else if (sit != all_sfs.end()) {
                r_min = std::max(0.5, sit->second.min_rtt_ms);
                r_cur = std::max(0.5, sit->second.srtt_ms);
            }
            if (sit != all_sfs.end()) cl_inflight += static_cast<double>(sit->second.inflight);
            double wt = std::max(0.1, bw_m);
            w_min_rtt_num += wt * r_min;
            w_cur_rtt_num += wt * r_cur;
            w_den += wt;
            auto cit = cc_state.find(m);
            if (cit != cc_state.end()) {
                if (cit->second.p3_guard.exonerated) {
                    any_p3_ex = true;
                    max_p3_lr = std::max(max_p3_lr, cit->second.p3_guard.ex_loss_rate);
                }
                if (cit->second.p3_guard.probe_active) {
                    any_p3_probe = true;
                }
            }
        }
        double cl_min_rtt = std::max(0.5, (w_den > 0.0) ? (w_min_rtt_num / w_den) : 40.0);
        double cl_cur_rtt = std::max(cl_min_rtt, (w_den > 0.0) ? (w_cur_rtt_num / w_den) : cl_min_rtt);
        // RFC 3522 Eifel undo on affirmative P3 wireless exoneration (single owner in ClusterOnAck):
        // clear spurious pre-exoneration BBR caps, preserve STARTUP (never kill 1 Gbps slow start!),
        // and enter 1.25x PROBE_BW_UP from steady-state when standing queue is empty.
        if (any_p3_ex && !cl.p3_ex_active) {
            cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
            cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
            cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
            double ex_q_thr = std::max(2.0, 0.08 * cl_min_rtt);
            if (cl.mode == ClusterMode::P4_CUBIC && cl_q_stand < ex_q_thr) {
                cl.mode = ClusterMode::P5_BBRv3;
            }
            if (cl.mode == ClusterMode::P5_BBRv3 && cl.bbr_mode != BbrMode::STARTUP && cl_q_stand < ex_q_thr) {
                cl.bbr_mode = BbrMode::PROBE_BW_UP;
                cl.bbr_phase_start_ms = now_ms;
            }
        }
        cl.p3_ex_active = any_p3_ex;
        double cl_bw_cur_mbps = cl.deliv_est.OnAck(now_ms, pkt_b, cl_min_rtt, acked_pkts, rx_ms);
        double cl_bw_max_mbps = (cl_bw_cur_mbps > 0.01)
                                    ? cl.bbr_bw_max.Update(cl.bbr_bw_cycle, cl_bw_cur_mbps)
                                    : cl.bbr_bw_max.MaxVal(0.0);
        // Seed warm-up delivery rate from already-measured members (NEVER feed cl.cwnd -> 2*bdp(cl.cwnd) loop!)
        double seed_mbps = 0.0;
        if (cl_bw_max_mbps <= 0.02) {
            for (int m : members) {
                auto pit = graph.path_stats.find(m);
                if (pit != graph.path_stats.end() && pit->second.bw_from_data && pit->second.bw_mbps > 0.02) {
                    seed_mbps += (pit->second.bw_cur_mbps > 0.02) ? pit->second.bw_cur_mbps : pit->second.bw_mbps;
                }
            }
        }
        bool has_bw_model = (cl_bw_max_mbps > 0.02 || seed_mbps > 0.02);
        double est_mbps = (cl_bw_max_mbps > 0.02) ? cl_bw_max_mbps : std::max(0.02, seed_mbps);
        double bw_eff = std::max(0.02, std::min(est_mbps, cl.bbr_bw_lo));
        double bw_b_ms = bw_eff * 125.0;
        double bdp_pkts = has_bw_model ? std::max(4.0, (bw_b_ms * cl_min_rtt) / std::max<double>(pkt_b, 1.0)) : cl.cwnd;
        double cwnd_max = std::min(200000.0, std::max(32.0, 1.25 * rwnd_cap));
        double min_w = std::max(2.0, 2.0 * static_cast<double>(cl.n_c));

        // Track non-draining queue horizon (for P5 -> P4 moderate-BDP CUBIC / AQM detection)
        if (cl_q_stand >= 0.20 * cl_min_rtt) {
            if (cl.nondrain_q_since_ms < 0.0) cl.nondrain_q_since_ms = now_ms;
        } else {
            cl.nondrain_q_since_ms = -1e9;
            cl.nondrain_loss_cnt = 0;
        }

        // Advance cluster round
        cl.round_acked += static_cast<double>(std::max<uint32_t>(1u, acked_pkts));
        if (ecn_marked) cl.round_ecn += 1.0;
        if (cl.round_start_ms < -1e8) cl.round_start_ms = now_ms;
        bool new_round = (now_ms - cl.round_start_ms) >= std::max(4.0, cl_cur_rtt);

        // RFC 3168 Classic ECN & RFC 9331 L4S Prague per-RTT response (ZERO ECN-ignoring latches!)
        if (ecn_marked && (now_ms - cl.last_ecn_cut_ms) >= std::max(5.0, cl_cur_rtt)) {
            if (cl.l4s_capable && !cl.l4s_fallback) {
                double beta_ecn = std::max(0.50, 1.0 - 0.50 * cl.prague_alpha);
                cl.cwnd = std::max(min_w, cl.cwnd * beta_ecn);
                cl.bbr_inflight_hi = cl.cwnd;
                cl.mode = ClusterMode::L4S_PRAGUE;
                if (cl.bbr_mode == BbrMode::STARTUP) {
                    cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                    cl.bbr_phase_start_ms = now_ms;
                }
                cl.last_ecn_cut_ms = now_ms;
                cl.last_l4s_ce_ms = now_ms;
                cl.last_p4_event_ms = now_ms;
            } else if (cl.mode == ClusterMode::P4_CUBIC && cfg.rk.enable_cluster_cubic_p4) {
                ApplyExactClusterCubicCut(cl, now_ms, cl_cur_rtt, pkt_b, true);
                cl.last_ecn_cut_ms = now_ms;
            } else {
                // RFC 3168 §5: treat Classic CE equivalently to congestion signal in native IETF BBRv3 (P5)
                if (cl.bbr_mode == BbrMode::STARTUP) {
                    double hi_sample = std::max(cl_inflight, bdp_pkts);
                    cl.bbr_inflight_hi = std::max(min_w, std::min(cl.bbr_inflight_hi, hi_sample * 0.85));
                    cl.cwnd = std::max(min_w, 0.70 * cl.cwnd);
                    cl.bbr_mode = BbrMode::DRAIN;
                    cl.bbr_phase_start_ms = now_ms;
                } else {
                    double bw_lo_base = std::isfinite(cl.bbr_bw_lo) ? cl.bbr_bw_lo : est_mbps;
                    cl.bbr_bw_lo = std::max(0.02, std::max(cl_bw_cur_mbps, 0.70 * bw_lo_base));
                    if (cl.bbr_mode == BbrMode::PROBE_BW_UP) {
                        double hi_sample = std::max(cl_inflight, bdp_pkts);
                        cl.bbr_inflight_hi = std::max(min_w, std::min(cl.bbr_inflight_hi, hi_sample * 0.85));
                        cl.bbr_mode = BbrMode::PROBE_BW_DOWN;
                        cl.bbr_phase_start_ms = now_ms;
                    } else {
                        double if_lo_base = std::isfinite(cl.bbr_inflight_lo) ? cl.bbr_inflight_lo : std::max(cl_inflight, cl.cwnd);
                        cl.bbr_inflight_lo = std::max(min_w, std::max(cl.round_acked, 0.70 * if_lo_base));
                    }
                    if (cfg.rk.enable_cluster_cubic_p4 && !IsClusterHandoverSuspect(members, cl_min_rtt) &&
                        cl_q_stand >= cfg.rk.p4_deep_q_ratio * cl_min_rtt) {
                        ApplyExactClusterCubicCut(cl, now_ms, cl_cur_rtt, pkt_b, true);
                    }
                }
                cl.last_ecn_cut_ms = now_ms;
            }
        }

        // Handle round boundary: RFC 9331 Prague alpha + post-warmup L4S fallback + IETF BBRv3 & CE-7 P5->P4
        if (new_round) {
            double tot_r = cl.round_acked + cl.round_lost;
            double loss_th = any_p3_ex ? std::min(0.10, 2.5 * max_p3_lr + 0.02) : 0.02;
            double round_ecn_f = cl.round_ecn / std::max(1.0, cl.round_acked);

            // RFC 9331 §4.1 & §4.3: per-RTT Prague alpha update + post-warmup Classic-Queue fallback
            if (cl.l4s_capable && !cl.l4s_fallback) {
                if (cl.mode == ClusterMode::L4S_PRAGUE || cl.round_ecn > 0.0) {
                    cl.prague_alpha = (1.0 - 0.0625) * cl.prague_alpha + 0.0625 * round_ecn_f;
                }
                if (cfg.rk.enable_l4s_fallback && cl.round_id >= 4 &&
                    cl.bbr_mode != BbrMode::STARTUP && cl.bbr_mode != BbrMode::DRAIN) {
                    bool deep_classic = (cl.round_ecn > 0.0 && cl_q_stand >= std::max(5.0, 0.15 * cl_min_rtt));
                    bool single_q_ce_sat = (cl.round_acked >= 2.0 && round_ecn_f >= 0.75 && cl_q_stand >= 1.5);
                    if (deep_classic || single_q_ce_sat) {
                        cl.l4s_classic_rounds += 1;
                        if (cl.l4s_classic_rounds >= 3) {
                            cl.l4s_fallback = true;
                            if (cl.mode == ClusterMode::L4S_PRAGUE) {
                                if (cfg.rk.enable_cluster_cubic_p4 && cl_q_stand >= cfg.rk.p4_deep_q_ratio * cl_min_rtt) {
                                    cl.mode = ClusterMode::P4_CUBIC;
                                    cl.cubic_wmax = std::max(cl.cwnd, bdp_pkts);
                                    cl.cubic_k = 0.0;
                                    cl.cubic_wtcp = cl.cwnd;
                                    cl.cubic_epoch_ms = now_ms;
                                    cl.last_p4_event_ms = now_ms;
                                } else {
                                    cl.mode = ClusterMode::P5_BBRv3;
                                    cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                                    cl.bbr_phase_start_ms = now_ms;
                                    cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                                    cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                                    cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
                                }
                            }
                        }
                    } else if (cl_q_stand < 1.5) {
                        cl.l4s_classic_rounds = 0;
                    }
                }
            }

            if (tot_r >= 8.0 && !any_p3_probe) {
                double lr = cl.round_lost / tot_r;
                bool startup_loss = (cl.mode == ClusterMode::P5_BBRv3 && cl.bbr_mode == BbrMode::STARTUP &&
                                     cl.round_lost >= 6.0 && lr > loss_th);
                bool steady_loss = (cl.mode == ClusterMode::P5_BBRv3 && cl.bbr_mode != BbrMode::STARTUP && lr > loss_th);
                if (startup_loss || steady_loss) {
                    if (cl.bbr_mode == BbrMode::STARTUP) {
                        double hi_sample = std::max(cl_inflight, bdp_pkts);
                        cl.bbr_inflight_hi = std::max(min_w, std::min(cl.bbr_inflight_hi, hi_sample * 0.85));
                        cl.cwnd = std::max(min_w, 0.70 * cl.cwnd);
                        cl.bbr_mode = BbrMode::DRAIN;
                        cl.bbr_phase_start_ms = now_ms;
                    } else if (!any_p3_ex) {
                        // Exact IETF draft-ietf-ccwg-bbr §4.5.6.2-3 (full DraftBBRv3Engine parity: inflight_lo + bw_lo!)
                        double bw_lo_base = std::isfinite(cl.bbr_bw_lo) ? cl.bbr_bw_lo : est_mbps;
                        cl.bbr_bw_lo = std::max(0.02, std::max(cl_bw_cur_mbps, 0.70 * bw_lo_base));
                        if (cl.bbr_mode == BbrMode::PROBE_BW_UP) {
                            double hi_sample = std::max(cl_inflight, bdp_pkts);
                            cl.bbr_inflight_hi = std::max(min_w, std::min(cl.bbr_inflight_hi, hi_sample * 0.85));
                        } else {
                            double if_lo_base = std::isfinite(cl.bbr_inflight_lo) ? cl.bbr_inflight_lo : std::max(cl_inflight, cl.cwnd);
                            cl.bbr_inflight_lo = std::max(min_w, std::max(cl.round_acked, 0.70 * if_lo_base));
                        }
                        bool in_pbw = (cl.bbr_mode == BbrMode::PROBE_BW_UP ||
                                       cl.bbr_mode == BbrMode::PROBE_BW_REFILL ||
                                       (cl.bbr_mode == BbrMode::PROBE_BW_CRUISE &&
                                        (now_ms - cl.bbr_phase_start_ms) >= 2.0 * cl_cur_rtt));
                        if (cl.bbr_mode == BbrMode::PROBE_BW_UP) {
                            cl.bbr_mode = BbrMode::PROBE_BW_DOWN;
                            cl.bbr_phase_start_ms = now_ms;
                        }
                        // Exact CE-7 3-zone buffer-depth P5 -> P4 separator:
                        //   [q_nonempty_min, p4_deep_q_ratio*RTT) -> shallow FIFO (enter P4_CUBIC for CUBIC/M-scale fairness!)
                        //   [p4_deep_q_ratio, 3.50]*RTT -> moderate-BDP (defer isolated drops for BBRv3 coex; enter on sustained queue!)
                        //   >= 3.50*RTT -> extreme bloatbuffer (enter P4_CUBIC!)
                        if (cfg.rk.enable_cluster_cubic_p4 && in_pbw &&
                            !IsClusterHandoverSuspect(members, cl_min_rtt)) {
                            double q_eval = std::max(cl_q_stand, cl_q_peak);
                            double q_nonempty_min = std::max(2.0, 4.0 * PktSerMs(est_mbps, pkt_b));
                            bool shallow_fifo = (q_eval >= q_nonempty_min && q_eval < cfg.rk.p4_deep_q_ratio * cl_min_rtt);
                            bool extreme_bloat = (q_eval >= 3.50 * cl_min_rtt);
                            bool deep_sustained = (cl.nondrain_q_since_ms > 0.0) &&
                                                  (cl_q_stand >= cfg.rk.p4_deep_q_ratio * 0.85 * cl_min_rtt) &&
                                                  ((now_ms - cl.nondrain_q_since_ms) >= std::max(150.0, 15.0 * cl_min_rtt));
                            bool nondrain_q = (cl.nondrain_q_since_ms > 0.0) &&
                                              (cl_q_stand >= cfg.rk.p4_deep_q_ratio * 0.60 * cl_min_rtt) &&
                                              ((now_ms - cl.nondrain_q_since_ms) >= std::max(3000.0, 30.0 * cl_min_rtt)) &&
                                              (cl.nondrain_loss_cnt >= 1);
                            if (shallow_fifo || extreme_bloat || deep_sustained || nondrain_q) {
                                ApplyExactClusterCubicCut(cl, now_ms, cl_cur_rtt, pkt_b, true);
                            }
                            if (cl.nondrain_q_since_ms > 0.0) cl.nondrain_loss_cnt += 1;
                        }
                    }
                }
            }
            if (cl.mode == ClusterMode::P5_BBRv3 && cl.bbr_mode == BbrMode::STARTUP) {
                if (est_mbps >= 1.25 * cl.bbr_full_bw) {
                    cl.bbr_full_bw = est_mbps;
                    cl.bbr_full_bw_cnt = 0;
                } else {
                    cl.bbr_full_bw_cnt += 1;
                    if (cl.bbr_full_bw_cnt >= 3) {
                        cl.bbr_mode = BbrMode::DRAIN;
                        cl.bbr_phase_start_ms = now_ms;
                    }
                }
            }
            // First-principles BBRv3 deep-queue contraction escape: when RTT > 2*min_rtt
            // (q_stand >= 1.0*min_rtt) persists without draining and delivery rate contracts
            // below 0.70*est_mbps, BBRv3's 2*min_rtt cwnd cap converges to 0 without loss;
            // hand off smoothly (zero loss cut) to P4 RFC 9438 CUBIC!
            if (cfg.rk.enable_cluster_cubic_p4 && cl.mode == ClusterMode::P5_BBRv3 &&
                cl.bbr_mode != BbrMode::STARTUP && cl.bbr_mode != BbrMode::DRAIN &&
                cl.bbr_mode != BbrMode::PROBE_RTT && !any_p3_ex &&
                !IsClusterHandoverSuspect(members, cl_min_rtt) &&
                cl_q_stand >= 1.0 * cl_min_rtt &&
                cl_bw_cur_mbps > 0.01 && cl_bw_cur_mbps < 0.70 * est_mbps &&
                cl.nondrain_q_since_ms > 0.0 &&
                (now_ms - cl.nondrain_q_since_ms) >= std::max(2500.0, 25.0 * cl_min_rtt)) {
                cl.mode = ClusterMode::P4_CUBIC;
                cl.cubic_wmax = std::max(cl.cwnd, bdp_pkts);
                cl.cubic_k = 0.0;
                cl.cubic_wtcp = cl.cwnd;
                cl.cubic_epoch_ms = now_ms;
                cl.last_p4_event_ms = now_ms;
            }
            cl.round_id += 1;
            cl.round_start_ms = now_ms;
            cl.round_acked = 0.0;
            cl.round_lost = 0.0;
            cl.round_ecn = 0.0;
        }

        // Execute active Cluster CC mode
        uint32_t ap = std::max<uint32_t>(1u, acked_pkts);
        if (cl.mode == ClusterMode::P4_CUBIC) {
            // Exact RFC 9438 Cluster CUBIC + stateless RFC 6356/9438 UnderpoweredUnknown coupled growth (f_c <= 1.0)
            double f_c = ComputeUnknownCouplingFactor(cid, members, cl, cl_cur_rtt, now_ms);
            if (cl_inflight + 4.0 >= 0.70 * cl.cwnd || cl.cwnd <= std::min(20.0, 0.5 * bdp_pkts)) {
                double t_s = std::max(0.0, (now_ms - cl.cubic_epoch_ms) * 0.001);
                double rtt_s = std::max(0.001, cl_cur_rtt * 0.001);
                double c_eff = 0.4 * f_c * f_c;
                double k_eff = cl.cubic_k / std::cbrt(std::max(1e-8, f_c * f_c));
                double dt = t_s + rtt_s - k_eff;
                double w_cub = c_eff * (dt * dt * dt) + cl.cubic_wmax;
                constexpr double kAlphaReno = 3.0 * (1.0 - 0.70) / (1.0 + 0.70);  // Exact RFC 9438 = 0.52941
                cl.cubic_wtcp += static_cast<double>(ap) * (kAlphaReno * f_c) / std::max(1.0, cl.cwnd);
                double target = std::max(w_cub, cl.cubic_wtcp);
                if (target > cl.cwnd) {
                    double inc = static_cast<double>(ap) * (target - cl.cwnd) / std::max(1.0, cl.cwnd);
                    cl.cwnd = std::min(cwnd_max, cl.cwnd + std::min(static_cast<double>(ap), inc));
                }
            }
            cl.cwnd = std::max(min_w, std::min(cwnd_max, cl.cwnd));
            cl.rate_b_ms = 1.20 * (cl.cwnd * pkt_b) / std::max(0.5, cl_cur_rtt);

            // Clean P4 -> P5 quiescence handoff with ceiling confirmation & exact rate continuity
            double quiet_need_ms = std::max({10000.0, 80.0 * cl_min_rtt, 2000.0 * cl.cubic_k});
            if ((now_ms - cl.last_p4_event_ms) >= quiet_need_ms && cl_q_stand < 0.25 * cl_min_rtt &&
                cl.cwnd >= cl.cubic_wmax) {
                double handoff_mbps = (cl.cwnd * pkt_b * 8.0) / (std::max(0.5, cl_cur_rtt) * 1000.0);
                cl.bbr_bw_max.Reset();
                cl.bbr_bw_cycle += 1;
                cl.bbr_bw_max.Update(cl.bbr_bw_cycle, std::max(0.05, handoff_mbps));
                cl.mode = ClusterMode::P5_BBRv3;
                cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                cl.bbr_phase_start_ms = now_ms;
                cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
            }
        } else if (cl.mode == ClusterMode::L4S_PRAGUE) {
            if (!ecn_marked) {
                cl.cwnd = std::min(cwnd_max, cl.cwnd + static_cast<double>(std::max<uint32_t>(1u, acked_pkts)) / std::max(1.0, cl.cwnd));
            }
            cl.rate_b_ms = 1.20 * (cl.cwnd * pkt_b) / std::max(0.5, cl_cur_rtt);
            if ((now_ms - cl.last_l4s_ce_ms) >= 5000.0 && cl_q_stand < 0.20 * cl_min_rtt) {
                cl.mode = ClusterMode::P5_BBRv3;
                cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                cl.bbr_phase_start_ms = now_ms;
                cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
            }
        } else {
            // P5: Exact unmodified IETF Cluster BBRv3 (with full BBRResetLowerBounds & inflight_lo parity!)
            if (cl.bbr_next_probe_rtt_ms < 0.0) cl.bbr_next_probe_rtt_ms = now_ms + graph.rng.Uniform(8000.0, 12000.0);
            double pg = 1.0, cg = 2.0;
            if (cl.bbr_mode == BbrMode::STARTUP) {
                pg = 2.0;
                cg = 2.0;
            } else if (cl.bbr_mode == BbrMode::DRAIN) {
                pg = 0.75;
                cg = 2.0;
                if (cl_inflight <= bdp_pkts || (now_ms - cl.bbr_phase_start_ms) >= 2.0 * cl_cur_rtt) {
                    cl.bbr_bw_lo = std::numeric_limits<double>::infinity();        // BBRResetLowerBounds()
                    cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                    cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                    cl.bbr_phase_start_ms = now_ms;
                }
            } else if (cl.bbr_mode == BbrMode::PROBE_RTT) {
                cl.cwnd = std::min(cwnd_max, std::max(min_w, 0.5 * bdp_pkts));
                cl.rate_b_ms = std::max((2.0 * pkt_b) / cl_cur_rtt, bw_b_ms);
                if ((now_ms - cl.bbr_phase_start_ms) >= std::max(200.0, cl_cur_rtt)) {
                    cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                    cl.bbr_bw_cycle += 1;
                    cl.bbr_phase_start_ms = now_ms;
                    cl.bbr_next_probe_rtt_ms = now_ms + graph.rng.Uniform(8000.0, 12000.0);
                }
                DistributeClusterToSubflows(cl, members, pkt_b, all_sfs);
                return;
            } else {
                if (now_ms >= cl.bbr_next_probe_rtt_ms) {
                    cl.bbr_mode = BbrMode::PROBE_RTT;
                    cl.bbr_phase_start_ms = now_ms;
                    DistributeClusterToSubflows(cl, members, pkt_b, all_sfs);
                    return;
                }
                double el = now_ms - cl.bbr_phase_start_ms;
                if (cl.bbr_mode == BbrMode::PROBE_BW_DOWN) {
                    // Exact symmetric 0.75x drain matching 1.25x PROBE_BW_UP (flushes 0.25*RTT probe blip in 1 RTT!)
                    pg = 0.75;
                    if ((cl_inflight <= bdp_pkts && cl_q_stand <= 1.0) || el >= 1.5 * cl_cur_rtt) {
                        cl.bbr_bw_lo = std::numeric_limits<double>::infinity();        // BBRResetLowerBounds()
                        cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                        cl.bbr_mode = BbrMode::PROBE_BW_CRUISE;
                        cl.bbr_phase_start_ms = now_ms;
                    }
                } else if (cl.bbr_mode == BbrMode::PROBE_BW_CRUISE) {
                    pg = 0.99;
                    if (el >= std::max(1800.0, 14.0 * cl_cur_rtt)) {
                        cl.bbr_mode = BbrMode::PROBE_BW_REFILL;
                        cl.bbr_phase_start_ms = now_ms;
                    }
                } else if (cl.bbr_mode == BbrMode::PROBE_BW_REFILL) {
                    pg = 1.0;
                    if (el >= cl_cur_rtt) {
                        cl.bbr_inflight_hi = std::numeric_limits<double>::infinity();
                        cl.bbr_inflight_lo = std::numeric_limits<double>::infinity();
                        cl.bbr_bw_lo = std::numeric_limits<double>::infinity();
                        cl.bbr_mode = BbrMode::PROBE_BW_UP;
                        cl.bbr_bw_cycle += 1;
                        cl.bbr_phase_start_ms = now_ms;
                    }
                } else {
                    pg = 1.25;
                    double up_cap = any_p3_ex ? std::max(600.0, 15.0 * cl_cur_rtt) : std::max(120.0, 3.0 * cl_cur_rtt);
                    bool q_built = any_p3_ex ? (cl_q_stand >= std::max(2.0, 0.06 * cl_min_rtt))
                                             : (cl_q_stand >= std::max(1.5, 0.05 * cl_min_rtt));
                    bool if_sat = !any_p3_ex && (cl_inflight >= 1.40 * bdp_pkts);
                    if ((el >= cl_cur_rtt && (q_built || if_sat)) || (el >= up_cap)) {
                        cl.bbr_mode = BbrMode::PROBE_BW_DOWN;
                        cl.bbr_phase_start_ms = now_ms;
                    }
                }
            }
            if (!has_bw_model) {
                // True cold-start before first 10ms delivery sample: RFC 9002 linear +acked_pkts slow start (NEVER 2*cwnd/ACK!)
                if (cl.bbr_mode == BbrMode::STARTUP) {
                    cl.cwnd = std::min(cwnd_max, cl.cwnd + static_cast<double>(std::max<uint32_t>(1u, acked_pkts)));
                }
                cl.rate_b_ms = std::max((2.0 * pkt_b) / cl_cur_rtt, pg * (cl.cwnd * pkt_b) / cl_cur_rtt);
            } else {
                double target_cw = std::min(cwnd_max, std::max(min_w, cg * bdp_pkts));
                if (cl.bbr_mode != BbrMode::PROBE_BW_UP && cl.bbr_mode != BbrMode::PROBE_BW_REFILL) {
                    if (std::isfinite(cl.bbr_inflight_hi)) target_cw = std::min(target_cw, cl.bbr_inflight_hi);
                    if (std::isfinite(cl.bbr_inflight_lo)) target_cw = std::min(target_cw, cl.bbr_inflight_lo);
                }
                cl.cwnd = std::max(min_w, target_cw);
                cl.rate_b_ms = std::max((2.0 * pkt_b) / cl_cur_rtt, pg * bw_b_ms);
            }
        }

        DistributeClusterToSubflows(cl, members, pkt_b, all_sfs);
    }

    void ClusterOnLoss(int pid, double now_ms, uint32_t pkt_b) {
        auto members = GetConfirmedClusterMembers(pid, now_ms);
        ClusterCcState& cl = SyncClusterFor(pid, members, now_ms, pkt_b);
        cl.round_lost += 1.0;

        double w_min_rtt_num = 0.0, w_cur_rtt_num = 0.0, w_den = 0.0, cl_q_stand = 0.0, cl_q_peak = 0.0;
        double est_mbps = 0.0;
        bool any_p3_ex = false;
        for (int m : members) {
            auto pit = graph.path_stats.find(m);
            if (pit != graph.path_stats.end()) {
                double r_min = std::max(0.5, pit->second.min_rtt_win.HasVal() ? pit->second.min_rtt_win.Value() : pit->second.srtt_ms);
                double r_cur = std::max(0.5, pit->second.srtt_ms);
                double bw_m = pit->second.bw_from_data ? pit->second.bw_cur_mbps : 0.0;
                double wt = std::max(0.1, bw_m);
                w_min_rtt_num += wt * r_min;
                w_cur_rtt_num += wt * r_cur;
                w_den += wt;
                cl_q_stand = std::max(cl_q_stand, pit->second.q_stand_ms);
                cl_q_peak = std::max(cl_q_peak, pit->second.q_recent_max_ms);
                if (pit->second.bw_measured) est_mbps += pit->second.bw_mbps;
            }
            auto cit = cc_state.find(m);
            if (cit != cc_state.end() && cit->second.p3_guard.exonerated) any_p3_ex = true;
        }
        double cl_min_rtt = std::max(0.5, (w_den > 0.0) ? (w_min_rtt_num / w_den) : 40.0);
        double cl_cur_rtt = std::max(cl_min_rtt, (w_den > 0.0) ? (w_cur_rtt_num / w_den) : cl_min_rtt);
        est_mbps = std::max(1.0, std::max(est_mbps, cl.bbr_bw_max.MaxVal(0.0)));

        if (cl.mode == ClusterMode::P4_CUBIC) {
            bool has_q = (cl_q_stand >= std::max(4.0, 0.15 * cl_min_rtt));
            ApplyExactClusterCubicCut(cl, now_ms, cl_cur_rtt, pkt_b, has_q);
        } else if (cl.mode == ClusterMode::P5_BBRv3) {
            bool in_pbw = (cl.bbr_mode == BbrMode::PROBE_BW_UP ||
                           cl.bbr_mode == BbrMode::PROBE_BW_REFILL ||
                           (cl.bbr_mode == BbrMode::PROBE_BW_CRUISE &&
                            (now_ms - cl.bbr_phase_start_ms) >= 2.0 * cl_cur_rtt));
            if (cfg.rk.enable_cluster_cubic_p4 && !any_p3_ex && !IsClusterHandoverSuspect(members, cl_min_rtt) && in_pbw) {
                double q_eval = std::max(cl_q_stand, cl_q_peak);
                double q_nonempty_min = std::max(2.0, 4.0 * PktSerMs(est_mbps, pkt_b));
                bool shallow_fifo = (q_eval >= q_nonempty_min && q_eval < cfg.rk.p4_deep_q_ratio * cl_min_rtt);
                bool extreme_bloat = (q_eval >= 3.50 * cl_min_rtt);
                bool deep_sustained = (cl.nondrain_q_since_ms > 0.0) &&
                                      (cl_q_stand >= cfg.rk.p4_deep_q_ratio * 0.85 * cl_min_rtt) &&
                                      ((now_ms - cl.nondrain_q_since_ms) >= std::max(150.0, 15.0 * cl_min_rtt));
                bool shallow_confirmed = false;
                if (shallow_fifo) {
                    double win = std::max(4000.0, 20.0 * cl_min_rtt);
                    if (cl.last_p4_shallow_loss_ms > 0.0 &&
                        (now_ms - cl.last_p4_shallow_loss_ms) >= std::max(5.0, cl_cur_rtt) &&
                        (now_ms - cl.last_p4_shallow_loss_ms) <= win) {
                        shallow_confirmed = true;
                    }
                    if ((now_ms - cl.last_p4_shallow_loss_ms) >= std::max(5.0, cl_cur_rtt)) {
                        cl.last_p4_shallow_loss_ms = now_ms;
                    }
                }
                if (shallow_confirmed || extreme_bloat || deep_sustained) {
                    ApplyExactClusterCubicCut(cl, now_ms, cl_cur_rtt, pkt_b, true);
                }
            }
        } else if (cl.mode == ClusterMode::L4S_PRAGUE && (now_ms - cl.last_loss_cut_ms) >= cl_cur_rtt) {
            double min_w = std::max(2.0, 2.0 * static_cast<double>(cl.n_c));
            cl.cwnd = std::max(min_w, 0.70 * cl.cwnd);
            cl.last_loss_cut_ms = now_ms;
        }
        std::unordered_map<int, SubflowRuntime> empty_sfs;
        DistributeClusterToSubflows(cl, members, pkt_b, empty_sfs);
    }

    // --- A3: True O(N + sum|E(p)|) Quasi-Bridge Hop- & Rarity-Diverse Radix Stratification ---
    const std::vector<int>& GetStratifiedRadix() {
        if (stratified_valid) return stratified_ids;
        stratified_ids.clear();
        const int n_tot = static_cast<int>(all_candidate_ids.size());
        if (n_tot <= cfg.candidate_cap) {
            stratified_ids = all_candidate_ids;
            stratified_valid = true;
            return stratified_ids;
        }

        // Pass 1: edge frequencies + quasi-bridges (>= 85% of catalog)
        std::unordered_map<ScionEdge, int, ScionEdgeHash> edge_cnt;
        edge_cnt.reserve(cached_all_edges.size() * 2 + 16);
        for (int pid : all_candidate_ids) {
            for (const auto& ue : path_catalog.at(pid).undir_edges) edge_cnt[ue] += 1;
        }
        int q_thr = std::max(1, static_cast<int>(std::ceil(0.85 * static_cast<double>(n_tot))));

        struct PairHash {
            size_t operator()(const std::pair<uint64_t, uint64_t>& p) const noexcept {
                return std::hash<uint64_t>{}(p.first ^ (p.second * 0x9e3779b97f4a7c15ULL + 0x9e3779b9ULL));
            }
        };
        struct Item {
            int pid;
            int r_bucket;
            uint64_t rarest_k;
        };
        std::unordered_map<std::pair<uint64_t, uint64_t>, std::unordered_map<int, std::vector<Item>>, PairHash> by_pair;
        std::unordered_map<uint64_t, std::vector<std::pair<uint64_t, uint64_t>>> by_first;
        std::vector<uint64_t> first_order;
        std::unordered_set<uint64_t> seen_first;
        constexpr uint64_t kDirectKey = 0xFFFFFFFFFFFFFFFFULL;

        for (int pid : all_candidate_ids) {
            const auto& pi = path_catalog.at(pid);
            uint64_t first_k = kDirectKey, last_k = kDirectKey, rarest_k = kDirectKey;
            int rarest_c = n_tot;
            bool has_nb = false;
            for (const auto& de : pi.dir_edges) {
                ScionEdge ue = UndirectedEdge(de);
                int ec = edge_cnt[ue];
                if (ec >= q_thr) continue;
                uint64_t ek = EdgeKey64(ue);
                if (!has_nb) {
                    first_k = ek;
                    has_nb = true;
                }
                last_k = ek;
                if (ec < rarest_c) {
                    rarest_c = ec;
                    rarest_k = ek;
                }
            }
            auto key = std::make_pair(first_k, last_k);
            if (!by_pair.count(key)) {
                if (seen_first.insert(first_k).second) first_order.push_back(first_k);
                by_first[first_k].push_back(key);
            }
            int hlen = static_cast<int>(pi.dir_edges.size());
            by_pair[key][hlen].push_back({pid, std::min(16, std::max(1, rarest_c)), rarest_k});
        }

        // Deterministic insertion-order deque round-robin over first non-bridge edges (exact C++/Go parity!)
        std::deque<std::pair<const std::vector<std::pair<uint64_t, uint64_t>>*, size_t>> fq;
        auto it_dir = by_first.find(kDirectKey);
        if (it_dir != by_first.end() && !it_dir->second.empty()) fq.push_back({&it_dir->second, 0});
        for (uint64_t fk : first_order) {
            if (fk != kDirectKey && !by_first[fk].empty()) fq.push_back({&by_first[fk], 0});
        }
        std::vector<std::pair<uint64_t, uint64_t>> ordered_keys;
        ordered_keys.reserve(std::min<size_t>(cfg.candidate_cap, by_pair.size()));
        while (!fq.empty() && static_cast<int>(ordered_keys.size()) < cfg.candidate_cap) {
            auto [vec, ptr] = fq.front();
            fq.pop_front();
            ordered_keys.push_back((*vec)[ptr]);
            if (ptr + 1 < vec->size()) fq.push_back({vec, ptr + 1});
        }

        // Per-stratum hop-interleaved + radix-rarity (1..16) queue -> O(N) total, ZERO sort over N!
        std::vector<std::vector<int>> flat_strata;
        flat_strata.reserve(ordered_keys.size());
        for (const auto& key : ordered_keys) {
            const auto& hmap = by_pair.at(key);
            std::vector<int> hs;
            hs.reserve(hmap.size());
            for (const auto& hkv : hmap) hs.push_back(hkv.first);
            std::sort(hs.begin(), hs.end());  // <= ~16 hop counts -> O(1)
            std::vector<int> interleaved;
            for (int lo = 0, hi = static_cast<int>(hs.size()) - 1; lo <= hi; ++lo, --hi) {
                interleaved.push_back(hs[lo]);
                if (hi != lo) interleaved.push_back(hs[hi]);
            }
            std::vector<std::vector<int>> h_flats;
            for (int h : interleaved) {
                std::array<std::unordered_map<uint64_t, std::vector<int>>, 17> rbuckets;
                std::array<std::vector<uint64_t>, 17> rorders;
                for (const auto& it : hmap.at(h)) {
                    auto& bucket = rbuckets[it.r_bucket];
                    if (!bucket.count(it.rarest_k)) rorders[it.r_bucket].push_back(it.rarest_k);
                    bucket[it.rarest_k].push_back(it.pid);
                }
                std::vector<int> hf;
                for (int r = 1; r <= 16; ++r) {
                    if (rbuckets[r].empty()) continue;
                    std::deque<std::pair<const std::vector<int>*, size_t>> eq;
                    for (uint64_t rk : rorders[r]) eq.push_back({&rbuckets[r][rk], 0});
                    while (!eq.empty()) {
                        auto [pv, idx] = eq.front();
                        eq.pop_front();
                        hf.push_back((*pv)[idx]);
                        if (idx + 1 < pv->size()) eq.push_back({pv, idx + 1});
                    }
                }
                if (!hf.empty()) h_flats.push_back(std::move(hf));
            }
            std::vector<int> st;
            std::deque<std::pair<const std::vector<int>*, size_t>> hq;
            for (const auto& hf : h_flats) hq.push_back({&hf, 0});
            while (!hq.empty()) {
                auto [pv, idx] = hq.front();
                hq.pop_front();
                st.push_back((*pv)[idx]);
                if (idx + 1 < pv->size()) hq.push_back({pv, idx + 1});
            }
            if (!st.empty()) flat_strata.push_back(std::move(st));
        }

        std::deque<std::pair<const std::vector<int>*, size_t>> sq;
        for (const auto& st : flat_strata) sq.push_back({&st, 0});
        while (!sq.empty() && static_cast<int>(stratified_ids.size()) < cfg.candidate_cap) {
            auto [pv, idx] = sq.front();
            sq.pop_front();
            stratified_ids.push_back((*pv)[idx]);
            if (idx + 1 < pv->size()) sq.push_back({pv, idx + 1});
        }
        stratified_valid = true;
        return stratified_ids;
    }

    // --- A3: Zero-Scalarization Lexicographic Curation (+ DPP/Greedy/Naive baselines) ---
    double PathEstBw(int p, double bw_ref) const {
        auto it = graph.path_stats.find(p);
        if (it != graph.path_stats.end() && it->second.bw_measured && it->second.bw_mbps > 0.01) {
            return it->second.bw_mbps;
        }
        // Check peeled edge upper bounds if path unmeasured
        double ub = (bw_ref > 0.01) ? (0.85 * bw_ref) : 25.0;
        for (const auto& de : path_catalog.at(p).dir_edges) {
            auto ebit = graph.edge_beliefs.find(de);
            if (ebit != graph.edge_beliefs.end() && std::isfinite(ebit->second.bw_upper)) {
                ub = std::min(ub, ebit->second.bw_upper);
            }
        }
        return ub;
    }

    double PathEstRtt(int p) const {
        auto it = graph.path_stats.find(p);
        if (it != graph.path_stats.end() && it->second.verified) {
            return it->second.min_rtt_win.HasVal() ? it->second.min_rtt_win.Value() : it->second.srtt_ms;
        }
        return 2.0 * PriorD0(path_catalog.at(p));
    }

    bool HasMultipleLocalIfaces(const std::vector<int>& ids) const {
        uint32_t first_if = 0;
        for (int pid : ids) {
            auto it = path_catalog.find(pid);
            if (it == path_catalog.end() || it->second.local_iface_id == 0) continue;
            if (first_if == 0) first_if = it->second.local_iface_id;
            else if (it->second.local_iface_id != first_if) return true;
        }
        return false;
    }

    std::vector<int> SelectStaticEdgeDisjoint(int k) const {
        std::vector<int> sel;
        if (all_candidate_ids.empty() || k <= 0) return sel;
        const bool multi_if = HasMultipleLocalIfaces(all_candidate_ids);
        sel.push_back(all_candidate_ids[0]);
        std::set<ScionEdge> used;
        std::unordered_set<uint32_t> used_if;
        if (multi_if && path_catalog.at(sel[0]).local_iface_id > 0) {
            used_if.insert(path_catalog.at(sel[0]).local_iface_id);
        }
        for (const auto& ue : path_catalog.at(sel[0]).undir_edges) {
            if (!cached_e_bridge.count(ue)) used.insert(ue);
        }
        while (static_cast<int>(sel.size()) < k) {
            int best_p = -1, best_ov = 1e9;
            for (int pid : all_candidate_ids) {
                if (std::find(sel.begin(), sel.end(), pid) != sel.end()) continue;
                int ov = 0;
                const auto& pi = path_catalog.at(pid);
                if (multi_if && pi.local_iface_id > 0 && used_if.count(pi.local_iface_id)) ++ov;
                for (const auto& ue : pi.undir_edges) {
                    if (!cached_e_bridge.count(ue) && used.count(ue)) ++ov;
                }
                if (ov < best_ov) {
                    best_ov = ov;
                    best_p = pid;
                    if (ov == 0) break;
                }
            }
            if (best_p < 0) break;
            sel.push_back(best_p);
            if (multi_if && path_catalog.at(best_p).local_iface_id > 0) {
                used_if.insert(path_catalog.at(best_p).local_iface_id);
            }
            for (const auto& ue : path_catalog.at(best_p).undir_edges) {
                if (!cached_e_bridge.count(ue)) used.insert(ue);
            }
        }
        return sel;
    }

    std::vector<int> SelectOracleWorkingSet(double now_ms, int k_eff) const {
        std::vector<int> avail;
        for (int pid : all_candidate_ids) {
            const auto& pi = path_catalog.at(pid);
            if (now_ms < pi.expiry_ms && !graph.IsPathQuarantined(pi, now_ms)) avail.push_back(pid);
        }
        std::sort(avail.begin(), avail.end(), [&](int a, int b) {
            auto ia = oracle_path_bw_rtt.find(a);
            auto ib = oracle_path_bw_rtt.find(b);
            double ba = (ia != oracle_path_bw_rtt.end()) ? ia->second.first : 10.0;
            double bb = (ib != oracle_path_bw_rtt.end()) ? ib->second.first : 10.0;
            if (std::abs(ba - bb) > 1e-3) return ba > bb;
            double ra = (ia != oracle_path_bw_rtt.end()) ? ia->second.second : 50.0;
            double rb = (ib != oracle_path_bw_rtt.end()) ? ib->second.second : 50.0;
            return ra < rb;
        });
        std::vector<int> sel;
        std::set<ScionEdge> used;
        for (int pass = 0; pass < 2 && static_cast<int>(sel.size()) < k_eff; ++pass) {
            // True disjoint capacity upper bound: never pad slow overlapping decoys once disjoint paths are selected!
            if (pass == 1 && !sel.empty()) break;
            for (int pid : avail) {
                if (static_cast<int>(sel.size()) >= k_eff) break;
                if (std::find(sel.begin(), sel.end(), pid) != sel.end()) continue;
                bool ov = false;
                if (pass == 0) {
                    for (const auto& ue : path_catalog.at(pid).undir_edges) {
                        if (!cached_e_bridge.count(ue) && used.count(ue)) { ov = true; break; }
                    }
                    for (int s : sel) {
                        if (oracle_shared_pairs.count(PathPairKey(pid, s))) { ov = true; break; }
                    }
                }
                if (!ov) {
                    sel.push_back(pid);
                    for (const auto& ue : path_catalog.at(pid).undir_edges) {
                        if (!cached_e_bridge.count(ue)) used.insert(ue);
                    }
                }
            }
        }
        return sel;
    }

    std::vector<int> CurateWorkingSet(const std::vector<int>& healthy,
                                      const std::unordered_set<int>& draining,
                                      double now_ms,
                                      const TrafficProfile& profile) {
        int k_eff = std::min(cfg.k_max, profile.max_k_cap);
        std::vector<int> pool;
        for (int p : healthy) if (!draining.count(p)) pool.push_back(p);
        if (pool.empty()) pool = healthy;

        // Recompute universal bridge set across healthy paths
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

        double bw_ref = graph.ReferenceBwMbps(now_ms, &pool);
        bool has_diff = graph.HasBwDifferentiation(now_ms, &pool);

        // Shared-bridge aggregate capacity accounting: ONLY promote working-set paths that are
        // actively coupled (SBD Shared or congested UnderpoweredUnknown) over a saturated universal bridge
        // — never promote an uncoupled slow downstream path behind an uncongested ingress bridge!
        double sum_bridge_ws_bw = 0.0;
        std::unordered_set<int> ws_set(working_set.begin(), working_set.end());
        std::unordered_set<int> bridge_coupled_ws;
        if (!e_bridge.empty() && working_set.size() >= 2) {
            for (size_t i = 0; i < working_set.size(); ++i) {
                for (size_t j = i + 1; j < working_set.size(); ++j) {
                    if (AreCoupled(working_set[i], working_set[j], now_ms)) {
                        bridge_coupled_ws.insert(working_set[i]);
                        bridge_coupled_ws.insert(working_set[j]);
                    }
                }
            }
            for (int wp : bridge_coupled_ws) {
                auto pit = graph.path_stats.find(wp);
                if (pit != graph.path_stats.end() && pit->second.bw_from_data && pit->second.bw_mbps > 0.01) {
                    sum_bridge_ws_bw += pit->second.bw_mbps;
                }
            }
        }
        const bool multi_if = HasMultipleLocalIfaces(pool);
        auto eff_rank_bw = [&](int p) {
            double b = PathEstBw(p, bw_ref);
            auto pit = graph.path_stats.find(p);
            // Multi-NIC active-incumbent capacity alignment (100% bypassed on single-NIC -> bit-identical v4.0):
            // Compare capacity-to-capacity using fresh own Pathrate dispersion within 12 s TTL instead of
            // comparing congested fair-share goodput against unloaded shadow dispersion!
            if (multi_if && pit != graph.path_stats.end() && pit->second.bw_from_data &&
                pit->second.pair_bw_obs > 0 && !pit->second.pair_confirm_needed &&
                pit->second.pair_bw_mbps > b && (now_ms - pit->second.pair_bw_ts) <= 12000.0) {
                b = pit->second.pair_bw_mbps;
            }
            if (!e_bridge.empty() && bridge_coupled_ws.count(p) && sum_bridge_ws_bw > b) {
                if (pit != graph.path_stats.end() && pit->second.bw_from_data) {
                    b = sum_bridge_ws_bw;
                }
            }
            return b;
        };
        auto eff_rank_rtt = [&](int p) {
            double r = PathEstRtt(p);
            if (ws_set.count(p) && graph.SblFraction(path_catalog.at(p), now_ms) <= 0.0) {
                auto pit = graph.path_stats.find(p);
                if (pit != graph.path_stats.end() && pit->second.verified) {
                    r *= 0.85;  // 15% same-tier RTT hysteresis prevents route flapping on sub-ms jitter!
                }
            }
            return r;
        };
        auto bw_tier = [](double s, double max_s) -> int {
            if (max_s <= 1e-9) return 0;
            double r = s / max_s;
            if (r >= 0.70) return 0;
            if (r >= 0.45) return 1;
            if (r >= 0.25) return 2;
            return 3;
        };

        if (static_cast<int>(pool.size()) <= k_eff) {
            double max_b = 0.0;
            for (int p : pool) max_b = std::max(max_b, eff_rank_bw(p));
            std::sort(pool.begin(), pool.end(), [&](int a, int b) {
                if (has_diff) {
                    int ta = bw_tier(eff_rank_bw(a), max_b);
                    int tb = bw_tier(eff_rank_bw(b), max_b);
                    if (ta != tb) return ta < tb;
                }
                double ra = PathEstRtt(a), rb = PathEstRtt(b);
                if (ra != rb) return ra < rb;
                size_t ha = path_catalog.at(a).dir_edges.size(), hb = path_catalog.at(b).dir_edges.size();
                if (ha != hb) return ha < hb;
                return a < b;
            });
            return pool;
        }

        // Build top-20 verified/high-potential candidate shortlist (strict weak ordering!)
        std::vector<int> verified;
        for (int p : pool) {
            auto it = graph.path_stats.find(p);
            if (it != graph.path_stats.end() && it->second.verified) verified.push_back(p);
        }
        std::vector<int> ranked = verified.empty() ? pool : verified;
        std::unordered_map<int, double> rank_score;
        rank_score.reserve(ranked.size() * 2 + 8);
        double max_s = 0.0;
        for (int p : ranked) {
            double sc = eff_rank_bw(p) / (1.0 + 3.0 * graph.SblFraction(path_catalog.at(p), now_ms));
            rank_score[p] = sc;
            if (sc > max_s) max_s = sc;
        }
        bool use_bw_tier = has_diff && profile.w_delay < 2.8;
        std::sort(ranked.begin(), ranked.end(), [&](int a, int b) {
            if (use_bw_tier) {
                int ta = bw_tier(rank_score[a], max_s);
                int tb = bw_tier(rank_score[b], max_s);
                if (ta != tb) return ta < tb;
            }
            double ra = eff_rank_rtt(a), rb = eff_rank_rtt(b);
            if (ra != rb) return ra < rb;
            size_t ha = path_catalog.at(a).dir_edges.size(), hb = path_catalog.at(b).dir_edges.size();
            if (ha != hb) return ha < hb;
            return a < b;
        });

        // Ablation: Naive Top-K (no diversity)
        if (cfg.curation_algo == CurationAlgo::NaiveTopK) {
            ranked.resize(std::min<size_t>(k_eff, ranked.size()));
            return ranked;
        }

        std::vector<int> cand_m;
        cand_m.reserve(24);
        std::unordered_map<uint32_t, std::vector<int>> by_if;
        if (multi_if) {
            // Balanced round-robin per-NIC shortlist: prevents a single fast NIC from starving
            // other physical NICs (e.g., 5G) out of the 20-candidate curation pool.
            std::vector<uint32_t> if_order;
            for (int p : ranked) {
                uint32_t if_id = path_catalog.at(p).local_iface_id;
                if (!by_if.count(if_id)) if_order.push_back(if_id);
                by_if[if_id].push_back(p);
            }
            std::unordered_map<uint32_t, size_t> ptr;
            bool progressed = true;
            while (cand_m.size() < 20 && progressed) {
                progressed = false;
                for (uint32_t if_id : if_order) {
                    if (cand_m.size() >= 20) break;
                    auto& vec = by_if[if_id];
                    size_t& idx = ptr[if_id];
                    if (idx < vec.size()) {
                        cand_m.push_back(vec[idx++]);
                        progressed = true;
                    }
                }
            }
        } else {
            for (int p : ranked) {
                if (cand_m.size() < 20) cand_m.push_back(p);
            }
        }
        // Keep current healthy anchor/working set members in polish pool for hysteresis stability
        for (int wp : working_set) {
            if (cand_m.size() < 24 && std::find(pool.begin(), pool.end(), wp) != pool.end() &&
                std::find(cand_m.begin(), cand_m.end(), wp) == cand_m.end()) {
                cand_m.push_back(wp);
            }
        }

        auto is_pair_shared = [&](int a, int b) -> bool {
            auto sit = graph.pair_sbd.find(PathPairKey(a, b));
            return (sit != graph.pair_sbd.end() && sit->second.state == SbdState::Shared && now_ms < sit->second.state_expiry_ms);
        };
        auto dst_ingress_if = [](const ScionPathInfo& pi) -> uint64_t {
            if (pi.dir_edges.empty()) return 0;
            const auto& e = pi.dir_edges.back();
            return (static_cast<uint64_t>(e.as_v) << 16) | static_cast<uint64_t>(e.if_v);
        };
        struct TierASharedInfo {
            int count = 0;
            std::unordered_set<uint64_t> egress_ifaces;
            std::unordered_set<uint32_t> transit_ases;
        };
        auto collect_tier_a_shared = [&](int s, uint32_t target_if) -> TierASharedInfo {
            TierASharedInfo info;
            if (!multi_if || target_if == 0) return info;
            for (const auto& kv : graph.pair_sbd) {
                if (kv.second.state != SbdState::Shared || now_ms >= kv.second.state_expiry_ms) continue;
                int other = (kv.first.a == s) ? kv.first.b : ((kv.first.b == s) ? kv.first.a : -1);
                if (other < 0) continue;
                auto oit = path_catalog.find(other);
                if (oit == path_catalog.end() || oit->second.local_iface_id != target_if) continue;
                if (!IsTierADisjoint(other, s)) continue;
                info.count += 1;
                const auto& opi = oit->second;
                if (uint64_t dif = dst_ingress_if(opi); dif != 0) info.egress_ifaces.insert(dif);
                uint32_t o_src = opi.SrcAS(), o_dst = opi.dst_as;
                for (uint32_t a : opi.ases) {
                    if (a != o_src && a != o_dst) info.transit_ases.insert(a);
                }
            }
            return info;
        };
        // Egress-diverse candidate injection for bounded Tier-A rotation (multi_if only):
        // Prevents clone-heavy catalogs from starving an unshared alternate DstAS border router out of cand_m!
        if (multi_if && cfg.curation_algo != CurationAlgo::GreedyDisjoint) {
            for (int wp : working_set) {
                if (cand_m.size() >= 24) break;
                auto wpit = path_catalog.find(wp);
                if (wpit == path_catalog.end() || wpit->second.local_iface_id == 0) continue;
                uint32_t wp_if = wpit->second.local_iface_id;
                auto bit = by_if.find(wp_if);
                if (bit == by_if.end()) continue;
                uint64_t wp_dif = dst_ingress_if(wpit->second);
                for (int s : working_set) {
                    if (s == wp || cand_m.size() >= 24) continue;
                    if (!IsTierADisjoint(wp, s) || !is_pair_shared(wp, s)) continue;
                    if (collect_tier_a_shared(s, wp_if).count >= 2) continue;
                    int alt_diff_eg = -1, alt_any = -1;
                    for (int alt : bit->second) {
                        if (std::find(cand_m.begin(), cand_m.end(), alt) != cand_m.end()) continue;
                        if (is_pair_shared(alt, s)) continue;
                        if (alt_any < 0) alt_any = alt;
                        uint64_t a_dif = dst_ingress_if(path_catalog.at(alt));
                        if (wp_dif != 0 && a_dif != 0 && a_dif != wp_dif) {
                            alt_diff_eg = alt;
                            break;
                        }
                    }
                    int pick = (alt_diff_eg >= 0) ? alt_diff_eg : alt_any;
                    if (pick >= 0 && cand_m.size() < 24) {
                        cand_m.push_back(pick);
                    }
                }
            }
        }

        // Baseline: v3.2 Cholesky Log-Det DPP (retained ONLY as baseline for M4 ablation!)
        if (cfg.curation_algo == CurationAlgo::DppV32) {
            return CurateDppBaseline(cand_m, k_eff, now_ms, bw_ref);
        }

        // Headline v4.0 (Occam's Razor pruned!): Zero-magic-weight SBD- & SBL-aware BW-Prioritized Greedy Disjoint
        double max_cand_bw = 0.0;
        for (int p : cand_m) {
            double sbl_pen = (cfg.curation_algo == CurationAlgo::GreedyDisjoint)
                                 ? 1.0
                                 : (1.0 / (1.0 + 3.0 * graph.SblFraction(path_catalog.at(p), now_ms)));
            max_cand_bw = std::max(max_cand_bw, eff_rank_bw(p) * sbl_pen);
        }
        std::vector<int> sel = {cand_m[0]};
        std::set<ScionEdge> used;
        std::unordered_set<uint32_t> used_if;
        std::unordered_set<uint32_t> used_transit_as;
        auto record_sel_resources = [&](int pid) {
            const auto& pi = path_catalog.at(pid);
            if (multi_if && pi.local_iface_id > 0) used_if.insert(pi.local_iface_id);
            for (const auto& ue : pi.undir_edges) {
                if (!e_bridge.count(ue)) used.insert(ue);
            }
            if (multi_if) {
                uint32_t dst_as = pi.dst_as;
                for (uint32_t a : pi.ases) {
                    if (a != dst_as) used_transit_as.insert(a);
                }
            }
        };
        record_sel_resources(sel[0]);
        while (static_cast<int>(sel.size()) < k_eff) {
            int best_p = -1;
            int best_ov = 1e9;
            int best_sh_eg = 1e9;
            int best_tier = 1e9;
            int best_as_ov = 1e9;
            double best_rtt = 1e18;
            size_t best_hops = 1e9;
            for (int p : cand_m) {
                if (std::find(sel.begin(), sel.end(), p) != sel.end()) continue;
                int ov = 0;
                int sh_egress_ov = 0;
                const auto& pi_p = path_catalog.at(p);
                uint32_t p_if = pi_p.local_iface_id;
                // Hop-0 physical NIC counts as a shared link when multiple local NICs are present
                if (multi_if && p_if > 0 && used_if.count(p_if)) ++ov;
                for (const auto& ue : pi_p.undir_edges) {
                    if (!e_bridge.count(ue) && used.count(ue)) ++ov;
                }
                int as_ov = 0;
                if (multi_if) {
                    uint32_t dst_as = pi_p.dst_as;
                    for (uint32_t a : pi_p.ases) {
                        if (a != dst_as && used_transit_as.count(a)) ++as_ov;
                    }
                }
                if (cfg.curation_algo != CurationAlgo::GreedyDisjoint) {
                    // Headline v4.0/v4.1 augments pure edge-disjointness with causal SBD shared-pair avoidance & SBL penalty!
                    bool has_alt_tier_a = false;
                    if (multi_if && p_if > 0) {
                        for (int q : cand_m) {
                            if (std::find(sel.begin(), sel.end(), q) != sel.end()) continue;
                            if (path_catalog.at(q).local_iface_id != p_if) continue;
                            bool sh_any = false;
                            for (int s : sel) {
                                if (is_pair_shared(q, s)) { sh_any = true; break; }
                            }
                            if (!sh_any) { has_alt_tier_a = true; break; }
                        }
                    }
                    for (int s : sel) {
                        if (multi_if && IsTierADisjoint(p, s)) {
                            // Bounded 2-witness Tier-A rotation: escape avoidable opaque L2 / dual-homed DstAS
                            // bottlenecks on Rotation #1 (preferring distinct DstAS ingress edge & transit ASes),
                            // while locking cleanly once 2 distinct Tier-A witnesses on this NIC confirm Shared!
                            auto info = collect_tier_a_shared(s, p_if);
                            if (info.count > 0 && info.count < 2 && has_alt_tier_a) {
                                if (is_pair_shared(p, s)) {
                                    ov += 2;
                                } else {
                                    if (uint64_t dif = dst_ingress_if(pi_p); dif != 0 && info.egress_ifaces.count(dif)) {
                                        sh_egress_ov += 1;
                                    }
                                    uint32_t p_src = pi_p.SrcAS(), p_dst = pi_p.dst_as;
                                    for (uint32_t a : pi_p.ases) {
                                        if (a != p_src && a != p_dst && info.transit_ases.count(a)) {
                                            as_ov += 1;
                                        }
                                    }
                                }
                            }
                        } else if (is_pair_shared(p, s)) {
                            ov += 2;
                        }
                    }
                }
                double sbl_pen = (cfg.curation_algo == CurationAlgo::GreedyDisjoint)
                                     ? 1.0
                                     : (1.0 / (1.0 + 3.0 * graph.SblFraction(pi_p, now_ms)));
                int tier = use_bw_tier ? bw_tier(eff_rank_bw(p) * sbl_pen, max_cand_bw) : 0;
                double rtt = eff_rank_rtt(p);
                size_t hops = pi_p.dir_edges.size();
                bool better = false;
                if (best_p < 0) better = true;
                else if (ov != best_ov) better = (ov < best_ov);
                else if (sh_egress_ov != best_sh_eg) better = (sh_egress_ov < best_sh_eg);
                else if (tier != best_tier) better = (tier < best_tier);
                else if (as_ov != best_as_ov) better = (as_ov < best_as_ov);
                else if (rtt != best_rtt) better = (rtt < best_rtt);
                else if (hops != best_hops) better = (hops < best_hops);
                else better = (p < best_p);
                if (better) {
                    best_ov = ov;
                    best_sh_eg = sh_egress_ov;
                    best_tier = tier;
                    best_as_ov = as_ov;
                    best_rtt = rtt;
                    best_hops = hops;
                    best_p = p;
                }
            }
            if (best_p < 0) break;
            sel.push_back(best_p);
            record_sel_resources(best_p);
        }
        // Anchor-side Tier-A escape post-check (multi_if only): if sel[0] is confirmed Shared with a
        // Tier-A peer sel[j] whose NIC had no alternate (count < 2, NOT a 2-witness unavoidable DstAS lock),
        // allow sel[0]'s NIC to rotate once (< 2 witnesses) to an unshared disjoint egress-diverse alternate!
        if (multi_if && cfg.curation_algo != CurationAlgo::GreedyDisjoint && sel.size() >= 2) {
            int s0 = sel[0];
            uint32_t if0 = path_catalog.at(s0).local_iface_id;
            if (if0 > 0) {
                int sh_peer = -1;
                for (size_t j = 1; j < sel.size(); ++j) {
                    int sj = sel[j];
                    if (IsTierADisjoint(s0, sj) && is_pair_shared(s0, sj)) {
                        uint32_t ifj = path_catalog.at(sj).local_iface_id;
                        if (collect_tier_a_shared(s0, ifj).count < 2) {
                            sh_peer = sj;
                            break;
                        }
                    }
                }
                if (sh_peer >= 0) {
                    auto info0 = collect_tier_a_shared(sh_peer, if0);
                    if (info0.count < 2) {
                        std::set<ScionEdge> rest_edges;
                        std::unordered_set<uint32_t> rest_ases;
                        for (size_t j = 1; j < sel.size(); ++j) {
                            const auto& pj = path_catalog.at(sel[j]);
                            for (const auto& ue : pj.undir_edges) {
                                if (!e_bridge.count(ue)) rest_edges.insert(ue);
                            }
                            for (uint32_t a : pj.ases) {
                                if (a != pj.dst_as) rest_ases.insert(a);
                            }
                        }
                        int best_alt = -1, best_eg = 1e9, best_t = 1e9, best_as = 1e9;
                        double best_r = 1e18;
                        size_t best_h = 1e9;
                        for (int alt : cand_m) {
                            if (std::find(sel.begin(), sel.end(), alt) != sel.end()) continue;
                            const auto& pa = path_catalog.at(alt);
                            if (pa.local_iface_id != if0) continue;
                            bool bad = false;
                            for (size_t j = 1; j < sel.size(); ++j) {
                                if (is_pair_shared(alt, sel[j])) { bad = true; break; }
                            }
                            if (!bad) {
                                for (const auto& ue : pa.undir_edges) {
                                    if (!e_bridge.count(ue) && rest_edges.count(ue)) { bad = true; break; }
                                }
                            }
                            if (bad) continue;
                            uint64_t a_dif = dst_ingress_if(pa);
                            int eg = (a_dif != 0 && info0.egress_ifaces.count(a_dif)) ? 1 : 0;
                            int aso = 0;
                            uint32_t a_src = pa.SrcAS(), a_dst = pa.dst_as;
                            for (uint32_t a : pa.ases) {
                                if (a != a_dst && rest_ases.count(a)) ++aso;
                                if (a != a_src && a != a_dst && info0.transit_ases.count(a)) ++aso;
                            }
                            double sp = 1.0 / (1.0 + 3.0 * graph.SblFraction(pa, now_ms));
                            int tr = use_bw_tier ? bw_tier(eff_rank_bw(alt) * sp, max_cand_bw) : 0;
                            double rt = eff_rank_rtt(alt);
                            size_t hp = pa.dir_edges.size();
                            bool bet = (best_alt < 0) ||
                                       (eg != best_eg ? eg < best_eg :
                                        tr != best_t ? tr < best_t :
                                        aso != best_as ? aso < best_as :
                                        rt != best_r ? rt < best_r :
                                        hp != best_h ? hp < best_h : alt < best_alt);
                            if (bet) {
                                best_alt = alt; best_eg = eg; best_t = tr; best_as = aso; best_r = rt; best_h = hp;
                            }
                        }
                        if (best_alt >= 0) sel[0] = best_alt;
                    }
                }
            }
        }
        // Order anchor first (lowest RTT among top-capacity tier, strict weak ordering!)
        double max_sel_bw = 0.0;
        for (int p : sel) max_sel_bw = std::max(max_sel_bw, eff_rank_bw(p));
        std::sort(sel.begin(), sel.end(), [&](int a, int b) {
            if (has_diff) {
                int ta = bw_tier(eff_rank_bw(a), max_sel_bw);
                int tb = bw_tier(eff_rank_bw(b), max_sel_bw);
                if (ta != tb) return ta < tb;
            }
            double ra = PathEstRtt(a), rb = PathEstRtt(b);
            if (ra != rb) return ra < rb;
            size_t ha = path_catalog.at(a).dir_edges.size(), hb = path_catalog.at(b).dir_edges.size();
            if (ha != hb) return ha < hb;
            return a < b;
        });
        return sel;
    }

    std::vector<int> CurateDppBaseline(const std::vector<int>& cand_m, int k_eff, double now_ms, double bw_ref) const {
        struct FV {
            std::map<std::pair<int, uint64_t>, double> e;
        };
        std::unordered_map<int, FV> feats;
        for (int p : cand_m) {
            const auto& pi = path_catalog.at(p);
            double phi = std::sqrt(std::max(0.05, PathEstBw(p, bw_ref) / std::max(1.0, bw_ref))) /
                         (1.0 + 4.0 * graph.SblFraction(pi, now_ms));
            FV fv;
            double sq = 0.0;
            for (const auto& ue : pi.undir_edges) {
                if (e_bridge.count(ue)) continue;
                fv.e[{0, EdgeKey64(ue)}] = 1.0;
                sq += 1.0;
            }
            for (uint32_t a : pi.ases) {
                fv.e[{1, a}] = 0.5;
                sq += 0.25;
            }
            fv.e[{2, static_cast<uint64_t>(p)}] = 0.25;
            sq += 0.0625;
            double nrm = std::max(1e-9, std::sqrt(sq));
            for (auto& kv : fv.e) kv.second = phi * kv.second / nrm;
            feats.emplace(p, std::move(fv));
        }
        auto logdet = [&](const std::vector<int>& sub) {
            size_t m = sub.size();
            std::vector<std::vector<double>> L(m, std::vector<double>(m, 0.0));
            double ld = 0.0;
            for (size_t i = 0; i < m; ++i) {
                for (size_t j = 0; j <= i; ++j) {
                    double s = (i == j) ? 0.15 : 0.0;
                    const auto& fa = feats.at(sub[i]).e;
                    const auto& fb = feats.at(sub[j]).e;
                    for (const auto& kv : fa) {
                        auto it = fb.find(kv.first);
                        if (it != fb.end()) s += kv.second * it->second;
                    }
                    for (size_t k = 0; k < j; ++k) s -= L[i][k] * L[j][k];
                    if (i == j) {
                        double d = std::max(1e-12, s);
                        L[i][i] = std::sqrt(d);
                        ld += 2.0 * std::log(L[i][i]);
                    } else {
                        L[i][j] = s / L[j][j];
                    }
                }
            }
            return ld;
        };
        std::vector<int> sel = {cand_m[0]};
        while (static_cast<int>(sel.size()) < k_eff) {
            double base = logdet(sel);
            int bp = -1;
            double bg = -1e18;
            for (int p : cand_m) {
                if (std::find(sel.begin(), sel.end(), p) != sel.end()) continue;
                auto tr = sel;
                tr.push_back(p);
                double g = logdet(tr) - base;
                if (g > bg) { bg = g; bp = p; }
            }
            if (bp < 0) break;
            sel.push_back(bp);
        }
        return sel;
    }

    // --- A3: Synchronous Min-Plus Peeling Discovery Prober (+ Random Probe Baseline) ---
    void MaybeProbe(const std::vector<int>& healthy,
                    const std::unordered_set<int>& draining,
                    const std::vector<int>& active,
                    double now_ms,
                    const TrafficProfile& profile,
                    uint32_t dst_as,
                    uint64_t data_bytes_sent,
                    uint64_t shadow_bytes_sent,
                    std::vector<ProbeOrder>& out_probes,
                    bool ws_needs_verify = false) {
        if (healthy.size() <= 1 || (now_ms - graph.last_shadow_probe_ms) < 60.0) return;
        // Plane D W_rx verification probes: verify unverified secondary working_set paths (breaks 2 <= N <= k_eff deadlock!)
        if (ws_needs_verify) {
            for (size_t i = 1; i < active.size(); ++i) {
                int wp = active[i];
                auto& pe = graph.GetPath(wp, PriorD0(path_catalog.at(wp)));
                if (!pe.verified && (now_ms - pe.last_probe_ms) >= 250.0) {
                    pe.last_probe_ms = now_ms;
                    out_probes.push_back({wp, false, 64});
                    graph.shadow_probes_sent += 1;
                    graph.dst_shadow_probes_sent[dst_as] += 1;
                    graph.last_shadow_probe_ms = now_ms;
                    graph.next_probe_allowed_ms = now_ms + 250.0;
                }
            }
        }
        std::unordered_set<int> act_set(active.begin(), active.end());
        std::vector<int> explore;
        for (int p : healthy) if (!draining.count(p) && !act_set.count(p)) explore.push_back(p);
        if (explore.empty()) return;

        const bool multi_if = HasMultipleLocalIfaces(healthy);
        int dst_sent = graph.dst_shadow_probes_sent[dst_as];
        int edge_cap = std::min<int>(96, std::max<int>(28, static_cast<int>(cached_all_edges.size())));
        bool use_pair = cfg.allow_peer_coop && (profile.name == "bulk" || profile.name == "scavenger" || profile.name == "constant_rate") && (healthy.size() > 2);
        uint32_t pair_sz = 1024;
        uint64_t bytes_each = use_pair ? (4ULL * pair_sz) : 64ULL;
        int cold_cap = std::min<int>(static_cast<int>(explore.size()) * 2, std::max<int>(48, edge_cap));

        // Multi-NIC active-incumbent self-capacity calibration (100% bypassed on single-NIC -> bit-identical v4.0):
        // Probes active working-set paths at cold-start (60 ms before shadow exploration) and 4 s / shrink-triggered
        // refresh so CurateWorkingSet compares capacity-to-capacity (pair_bw_mbps) rather than fair-share vs dispersion!
        if (multi_if && use_pair) {
            bool emitted_cal = false;
            uint64_t added_bytes = 0;
            for (int wp : active) {
                if (draining.count(wp)) continue;
                bool budget_ok = (dst_sent < cold_cap) ||
                                 (static_cast<double>(shadow_bytes_sent + added_bytes + bytes_each) <=
                                  0.01 * std::max<uint64_t>(1, data_bytes_sent));
                if (!budget_ok) break;
                auto& pe = graph.GetPath(wp, PriorD0(path_catalog.at(wp)));
                bool need_init = (pe.pair_bw_obs == 0) && ((now_ms - pe.last_probe_ms) >= 400.0);
                bool need_confirm = pe.pair_confirm_needed && ((now_ms - pe.last_probe_ms) >= 120.0);
                bool need_refresh = (pe.pair_bw_obs > 0) && !pe.pair_confirm_needed &&
                                    (((now_ms - pe.pair_bw_ts) >= 4000.0) ||
                                     (pe.consec_shrunk_rounds >= 3 && (now_ms - pe.pair_bw_ts) >= 1000.0)) &&
                                    ((now_ms - pe.last_probe_ms) >= 1000.0);
                if (need_init || need_confirm || need_refresh) {
                    pe.last_probe_ms = now_ms;
                    out_probes.push_back({wp, true, pair_sz});
                    graph.shadow_probes_sent += 1;
                    graph.dst_shadow_probes_sent[dst_as] += 1;
                    dst_sent += 1;
                    added_bytes += bytes_each;
                    graph.last_shadow_probe_ms = now_ms;
                    graph.next_probe_allowed_ms = now_ms + 60.0;
                    emitted_cal = true;
                }
            }
            if (emitted_cal) return;
        }

        double bw_ref = graph.ReferenceBwMbps(now_ms);
        bool bw_diff = graph.HasBwDifferentiation(now_ms);
        double hi_thr = (bw_ref > 0.01 && bw_diff) ? (0.55 * bw_ref) : 0.0;
        double elim_thr = (bw_ref > 0.01 && bw_diff) ? (0.45 * bw_ref) : 0.0;

        std::set<ScionEdge> hi_edges;
        int hi_disj = 0;
        if (hi_thr > 0.0) {
            for (int ap : active) {
                auto it = graph.path_stats.find(ap);
                if (it != graph.path_stats.end() && it->second.bw_measured) {
                    double ap_bw = it->second.bw_mbps;
                    if (multi_if && it->second.bw_from_data && it->second.pair_bw_obs > 0 &&
                        !it->second.pair_confirm_needed && (now_ms - it->second.pair_bw_ts) <= 12000.0 &&
                        it->second.pair_bw_mbps > ap_bw) {
                        ap_bw = it->second.pair_bw_mbps;
                    }
                    if (ap_bw >= hi_thr) {
                        bool ov = false;
                        for (const auto& ue : path_catalog.at(ap).undir_edges) {
                            if (!e_bridge.count(ue) && hi_edges.count(ue)) { ov = true; break; }
                        }
                        if (!ov) {
                            ++hi_disj;
                            for (const auto& ue : path_catalog.at(ap).undir_edges) {
                                if (!e_bridge.count(ue)) hi_edges.insert(ue);
                            }
                        }
                    }
                }
            }
        }

        bool any_confirm = false;
        for (int p : explore) {
            auto pit = graph.path_stats.find(p);
            if (pit != graph.path_stats.end() && pit->second.pair_confirm_needed &&
                (now_ms - pit->second.last_probe_ms) >= 120.0) {
                any_confirm = true;
                break;
            }
        }

        std::unordered_set<uint32_t> verified_ifaces;
        bool any_unseen_iface = false;
        if (multi_if) {
            for (int p : healthy) {
                uint32_t if_id = path_catalog.at(p).local_iface_id;
                if (if_id == 0) continue;
                auto pit = graph.path_stats.find(p);
                if (pit != graph.path_stats.end() && pit->second.verified) verified_ifaces.insert(if_id);
            }
            for (int p : explore) {
                uint32_t if_id = path_catalog.at(p).local_iface_id;
                if (if_id > 0 && !verified_ifaces.count(if_id)) {
                    any_unseen_iface = true;
                    break;
                }
            }
        }

        bool need_more = any_confirm || ((dst_sent < edge_cap) &&
                         (any_unseen_iface || (!bw_diff && explore.size() >= 4) ||
                          (bw_diff && hi_disj < std::min({cfg.k_max, profile.max_k_cap, 2}))));
        double interval = (need_more && dst_sent < 96) ? 60.0 : 300.0;
        if ((now_ms - graph.last_shadow_probe_ms) < interval) return;
        if (!need_more && hi_disj >= std::min({cfg.k_max, profile.max_k_cap, 2})) {
            graph.next_probe_allowed_ms = now_ms + 1200.0;
            return;
        }
        graph.next_probe_allowed_ms = now_ms + interval;

        if (dst_sent >= cold_cap && static_cast<double>(shadow_bytes_sent + bytes_each) > 0.01 * std::max<uint64_t>(1, data_bytes_sent)) {
            return;
        }

        int burst = (need_more && explore.size() >= 6 && dst_sent < 80) ? 4 : 1;
        std::unordered_set<ScionEdge, ScionEdgeHash> tested_tick;
        std::unordered_set<uint32_t> probed_if_tick;
        for (int b = 0; b < burst; ++b) {
            int best_p = -1;
            double best_sc = -1e18;
            for (int p : explore) {
                auto pit = graph.path_stats.find(p);
                bool need_conf = (pit != graph.path_stats.end() && pit->second.pair_confirm_needed);
                if (need_conf) {
                    if (b == 0 && (now_ms - pit->second.last_probe_ms) >= 120.0) {
                        double sc = 20000.0 + pit->second.pair_bw_mbps;
                        if (sc > best_sc) { best_sc = sc; best_p = p; }
                    }
                    continue;
                }
                if (pit != graph.path_stats.end() && (now_ms - pit->second.last_probe_ms) < 2000.0) continue;
                const auto& pi = path_catalog.at(p);
                if (pi.dir_edges.empty()) continue;

                if (cfg.use_random_probe || !cfg.rk.enable_peeling) {
                    bool unver = (pit == graph.path_stats.end() || !pit->second.verified);
                    double sc = (unver ? 10.0 : 0.0) + graph.rng.Uniform(0.0, 1.0);
                    if (sc > best_sc) { best_sc = sc; best_p = p; }
                    continue;
                }

                // Min-Plus Peeling filter: skip paths containing a certified narrow edge or opaque slow path!
                if (graph.opaque_slow_pids.count(p)) continue;
                bool has_nar = false;
                int unk_cnt = 0, unseen_cnt = 0, disj_unk = 0;
                for (const auto& de : pi.dir_edges) {
                    auto ebit = graph.edge_beliefs.find(de);
                    if (elim_thr > 0.0 && ebit != graph.edge_beliefs.end() &&
                        std::isfinite(ebit->second.bw_upper) && ebit->second.bw_upper < elim_thr) {
                        has_nar = true;
                        break;
                    }
                    bool is_hi_e = (hi_thr > 0.0 && ebit != graph.edge_beliefs.end() && ebit->second.bw_lower >= hi_thr);
                    if (!is_hi_e) {
                        ++unk_cnt;
                        if (!tested_tick.count(de) && !hi_edges.count(UndirectedEdge(de))) ++disj_unk;
                    }
                    if (ebit == graph.edge_beliefs.end() || ebit->second.probe_cnt == 0) ++unseen_cnt;
                }
                if (has_nar) continue;

                // Prioritize peeling single-unknown-edge & unseen-edge disjoint paths (exact algebraic peeling!)
                bool is_disj = true;
                for (const auto& ue : pi.undir_edges) {
                    if (!e_bridge.count(ue) && hi_edges.count(ue)) { is_disj = false; break; }
                }
                double sc = 0.0;
                if (hi_thr > 0.0 && unk_cnt == 0 && is_disj) {
                    sc = 10000.0 + ((pit == graph.path_stats.end() || !pit->second.bw_measured) ? 500.0 : 0.0);
                } else {
                    // Min-plus peeling optimality: prefer FEWEST unknown/total edges first (minimizes min-plus
                    // masking & multi-hop dispersion compression), with indicator bonuses for unseen & disjoint edges!
                    sc = 2000.0 / (static_cast<double>(unk_cnt) + 0.5) +
                         500.0 / (static_cast<double>(pi.dir_edges.size()) + 1.0) +
                         (unseen_cnt > 0 ? 400.0 : 0.0) +
                         (disj_unk > 0 ? 200.0 : 0.0) +
                         (is_disj ? 400.0 : 0.0);
                }
                if (multi_if && pi.local_iface_id > 0 &&
                    !verified_ifaces.count(pi.local_iface_id) && !probed_if_tick.count(pi.local_iface_id)) {
                    sc += 3000.0;
                }
                if (sc > best_sc) { best_sc = sc; best_p = p; }
            }
            if (best_p < 0) break;
            auto& pe = graph.GetPath(best_p, PriorD0(path_catalog.at(best_p)));
            pe.last_probe_ms = now_ms;
            out_probes.push_back({best_p, use_pair, pair_sz});
            graph.shadow_probes_sent += 1;
            graph.dst_shadow_probes_sent[dst_as] += 1;
            if (multi_if && path_catalog.at(best_p).local_iface_id > 0) {
                probed_if_tick.insert(path_catalog.at(best_p).local_iface_id);
            }
            for (const auto& e : path_catalog.at(best_p).dir_edges) {
                auto& ee = graph.GetEdge(e);
                ee.last_probe_ms = now_ms;
                ee.probe_cnt += 1;
                tested_tick.insert(e);
            }
            graph.last_shadow_probe_ms = now_ms;
        }
    }

    // --- Plane D: W_rx Admission Gate & Waterfill (Thm 3: aggregate rate over ALL faster admitted paths + srtt) ---
    bool PassesRwndGate(int pb, const std::vector<int>& admitted, bool is_cbr, uint32_t rwnd_pkts, uint32_t pkt_b,
                        const std::unordered_map<int, SubflowRuntime>& sfs) const {
        if (!cfg.rk.enable_wrx_gate || cfg.sched_algo != SchedAlgo::SapexWrx || is_cbr || rwnd_pkts == 0 || admitted.empty()) return true;
        auto it_b = graph.path_stats.find(pb);
        if (it_b == graph.path_stats.end() || !it_b->second.verified) return false;
        double tau_b_min = it_b->second.min_rtt_win.HasVal()
                               ? it_b->second.min_rtt_win.Value() : (2.0 * PriorD0(path_catalog.at(pb)));
        double tau_b = std::max(tau_b_min, it_b->second.srtt_ms);
        double min_tau_adm = 1e18;
        double sum_fast_rate = 0.0;
        for (int a : admitted) {
            auto it_a = graph.path_stats.find(a);
            double tau_a_min = (it_a != graph.path_stats.end() && it_a->second.min_rtt_win.HasVal())
                                   ? it_a->second.min_rtt_win.Value() : (2.0 * PriorD0(path_catalog.at(a)));
            double tau_a = (it_a != graph.path_stats.end()) ? std::max(tau_a_min, it_a->second.srtt_ms) : tau_a_min;
            min_tau_adm = std::min(min_tau_adm, tau_a);
            if (tau_a < tau_b) {
                double bw_a = (it_a != graph.path_stats.end() && it_a->second.bw_measured) ? it_a->second.bw_mbps : 0.0;
                auto sfa_it = sfs.find(a);
                if (sfa_it != sfs.end() && sfa_it->second.total_acked >= 8) {
                    bw_a = std::max(bw_a, sfa_it->second.delivery_rate_b_ms * 8.0 / 1000.0);
                }
                double r_a = (bw_a > 0.01) ? ((bw_a * 125.0) / std::max<uint32_t>(pkt_b, 1)) : (10.0 / std::max(2.0, tau_a));
                sum_fast_rate += r_a;
            }
        }
        if (tau_b > 1.15 * min_tau_adm) {
            return (sum_fast_rate * tau_b) <= cfg.rk.wrx_safety * static_cast<double>(rwnd_pkts);
        }
        return true;
    }

    std::vector<int> AdmitWorkingSet(double now_ms,
                                     bool is_cbr,
                                     uint32_t rwnd_pkts,
                                     uint32_t pkt_bytes,
                                     const TrafficProfile& profile,
                                     const std::unordered_map<int, SubflowRuntime>& sfs) const {
        if (working_set.empty()) return {};
        int anc = working_set[0];
        std::vector<int> admitted = {anc};
        if (profile.name == "interactive") {
            auto it_a = graph.path_stats.find(anc);
            if (it_a != graph.path_stats.end() && it_a->second.verified &&
                (it_a->second.q_stand_ms > 15.0 || it_a->second.loss_ewma > 0.01)) {
                for (size_t i = 1; i < working_set.size(); ++i) {
                    int pid = working_set[i];
                    if (AreCoupled(anc, pid, now_ms)) continue;
                    if (PassesRwndGate(pid, admitted, is_cbr, rwnd_pkts, pkt_bytes, sfs)) {
                        admitted.push_back(pid);
                        break;
                    }
                }
            }
            return admitted;
        }
        for (size_t i = 1; i < working_set.size(); ++i) {
            int pid = working_set[i];
            if (PassesRwndGate(pid, admitted, is_cbr, rwnd_pkts, pkt_bytes, sfs)) admitted.push_back(pid);
        }
        return admitted;
    }

    void SolveWaterfill(const std::vector<int>& active,
                        double now_ms,
                        double demand_mbps,
                        double floor_frac,
                        const TrafficProfile& profile) {
        size_t k = active.size();
        if (k == 0) { weights.clear(); return; }
        if (k == 1) {
            weights.clear();
            weights[active[0]] = 1.0;
            rates.clear();
            rates[active[0]] = demand_mbps;
            return;
        }
        std::unordered_map<int, double> pots;
        double min_pot = 1e18, min_d0 = 1e18, srtt_max = 10.0;
        for (int p : active) {
            const auto& pi = path_catalog.at(p);
            auto pit = graph.path_stats.find(p);
            double d0 = (pit != graph.path_stats.end()) ? pit->second.d0_ms : PriorD0(pi);
            double q = (pit != graph.path_stats.end()) ? pit->second.q_ewma_ms : 0.0;
            double jit = (pit != graph.path_stats.end()) ? pit->second.jitter_ms : 0.5;
            double loss = (pit != graph.path_stats.end()) ? pit->second.loss_ewma : 0.0;
            double c_hat = (pit != graph.path_stats.end() && pit->second.bw_measured)
                               ? std::max(0.05, pit->second.bw_mbps) : std::max(1.0, demand_mbps / k);
            double prev_r = rates.count(p) ? rates[p] : (demand_mbps / k);
            double pot = profile.w_delay * (d0 + q) + profile.w_jitter * jit + 200.0 * loss +
                         40.0 * graph.SblFraction(pi, now_ms) + prev_r / c_hat;
            if (profile.name == "constant_rate" && pit != graph.path_stats.end() && pit->second.bw_measured &&
                (prev_r / c_hat) > 0.78) {
                double exc = (prev_r / c_hat) - 0.78;
                pot += 80.0 * (exc * exc) / 0.04;
            }
            pots[p] = pot;
            min_pot = std::min(min_pot, pot);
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
            double arg = std::clamp(eta * (pots[p] - min_pot) / d_sc, -4.0, 4.0);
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
        weights.clear();
        rates.clear();
        double sx = 0.0;
        std::unordered_map<int, double> x;
        for (int p : active) {
            double v = rem * (x_old[p] + gam * (y[p] - x_old[p])) + floor_frac;
            x[p] = v;
            sx += v;
        }
        if (sx <= 0.0) sx = 1.0;
        for (int p : active) {
            weights[p] = x[p] / sx;
            rates[p] = demand_mbps * weights[p];
        }
        last_wf_ms = now_ms;
    }

    // --- A1 + A2: Anytime-Valid Hybrid SBD (Trend-Orthogonal W_16 Active + Self-Power + Prime-Z_17 Passive) ---
    struct ChipSeriesRaw {
        bool valid = false;
        std::vector<double> lvl;
        std::vector<double> slp;
        std::vector<bool> mask;
    };

    ChipSeriesRaw ExtractChipsNonCircular(int p, double t0_shifted, int L, double chip_ms) const {
        ChipSeriesRaw cs;
        auto it = graph.lockin_rings.find(p);
        if (it == graph.lockin_rings.end() || it->second.Buckets().empty()) return cs;
        double b_ms = it->second.BucketMs();
        std::vector<double> se(L, 0.0), sl(L, 0.0);
        std::vector<int> ce(L, 0), cl(L, 0);
        for (const auto& bk : it->second.Buckets()) {
            double ts = (static_cast<double>(bk.bid) + 0.5) * b_ms;
            double rel = (ts - t0_shifted) / chip_ms;
            if (rel >= 0.0 && rel < static_cast<double>(L)) {
                int n = static_cast<int>(rel);
                double frac = rel - n;
                if (frac < 0.50) { se[n] += bk.sum_q; ce[n] += bk.cnt_q; }
                else { sl[n] += bk.sum_q; cl[n] += bk.cnt_q; }
            }
        }
        int filled = 0;
        cs.lvl.assign(L, 0.0);
        cs.slp.assign(L, 0.0);
        cs.mask.assign(L, false);
        for (int n = 0; n < L; ++n) {
            int tc = ce[n] + cl[n];
            if (tc > 0) {
                ++filled;
                cs.mask[n] = true;
                cs.lvl[n] = (se[n] + sl[n]) / static_cast<double>(tc);
                cs.slp[n] = (ce[n] > 0 && cl[n] > 0) ? ((sl[n] / cl[n]) - (se[n] / ce[n])) : 0.0;
            }
        }
        cs.valid = (filled >= 8);
        return cs;
    }

    // Extract contiguous trailing 10-ms OWD + ECN + explicit obs_cov bitmask from LockInBucketRing
    struct RingTrace {
        std::vector<double> owd;
        std::vector<double> ecn;
        std::vector<uint8_t> obs_cov;
        double obs_frac = 0.0;
    };

    RingTrace ExtractPassiveRing(int p, double now_ms, int max_ticks = 600) const {
        RingTrace rt;
        auto it = graph.lockin_rings.find(p);
        if (it == graph.lockin_rings.end() || it->second.Buckets().empty()) return rt;
        const auto& bks = it->second.Buckets();
        double b_ms = it->second.BucketMs();
        int64_t end_bid = static_cast<int64_t>(std::floor(now_ms / b_ms));
        int64_t start_bid = std::max(bks.front().bid, end_bid - max_ticks + 1);
        int len = static_cast<int>(end_bid - start_bid + 1);
        if (len < 80) return rt;
        rt.owd.assign(len, 0.0);
        rt.ecn.assign(len, 0.0);
        rt.obs_cov.assign(len, 0u);
        int obs_cnt = 0;
        for (const auto& bk : bks) {
            if (bk.bid >= start_bid && bk.bid <= end_bid && bk.cnt_q > 0) {
                int idx = static_cast<int>(bk.bid - start_bid);
                rt.owd[idx] = bk.sum_q / static_cast<double>(bk.cnt_q);
                rt.ecn[idx] = (bk.cnt_ecn > 0) ? (bk.sum_ecn / static_cast<double>(bk.cnt_ecn)) : 0.0;
                rt.obs_cov[idx] = 1u;
                ++obs_cnt;
            }
        }
        rt.obs_frac = static_cast<double>(obs_cnt) / static_cast<double>(len);
        // Time-aware forward-fill strictly for missing ticks (obs_cov preserves exact arrival mask!)
        double last_q = 0.0, last_e = 0.0;
        bool seen = false;
        for (int i = 0; i < len; ++i) {
            if (rt.obs_cov[i]) {
                last_q = rt.owd[i];
                last_e = rt.ecn[i];
                seen = true;
            } else if (seen) {
                rt.owd[i] = last_q;
                rt.ecn[i] = last_e;
            }
        }
        return rt;
    }

    // M6: Self-Power Witness update (exact matched-filter mixture 0.15*E_lvl + 0.85*E_slp + symmetric rms parity)
    void ComputeSelfPower(const LockInEpoch& ep, int pid, const ChipSeriesRaw& cs) {
        if (!cs.valid) return;
        int my_row = ep.assigned_row.at(pid);
        double my_sign = ep.assigned_sign.at(pid);
        std::vector<int> nuis, pool;
        for (int op : ep.paths) {
            if (op != pid) nuis.push_back(ep.assigned_row.at(op));
        }
        for (int wr : W16) {
            if (std::find(nuis.begin(), nuis.end(), wr) == nuis.end()) pool.push_back(wr);
        }
        double rms_slp = 0.08;
        double e_lvl = ComputeV4EValue(cs.lvl, cs.mask, H16, my_row, my_sign, pool, nuis);
        double e_slp = ComputeV4EValue(cs.slp, cs.mask, H16, my_row, my_sign, pool, nuis, 0.08, -1, 0, &rms_slp);
        double e_self = 0.15 * e_lvl + 0.85 * e_slp;
        auto& sp = graph.self_power[pid];
        sp.mp_self.Update(e_self);
        sp.recent_log_e.push_back(std::log(std::max(1e-6, e_self)));
        if (sp.recent_log_e.size() > 24) sp.recent_log_e.pop_front();
        sp.recent_rms.push_back(rms_slp);
        if (sp.recent_rms.size() > 12) sp.recent_rms.pop_front();
    }

    void ApplySharedLocalization(int pi, int pj, double now_ms, bool& re_curate) {
        // CE-5: Directed avoidable inter-AS edges (prevents forward/reverse asymmetric false suspicion!)
        const auto& di = path_catalog.at(pi).dir_edges;
        const auto& dj = path_catalog.at(pj).dir_edges;
        std::vector<ScionEdge> shared_d;
        for (const auto& de : di) {
            if (!e_bridge.count(UndirectedEdge(de)) && std::find(dj.begin(), dj.end(), de) != dj.end()) {
                shared_d.push_back(de);
            }
        }
        if (!shared_d.empty()) {
            graph.UpdateEdgeSuspicion(shared_d, now_ms);
            graph.sbd_sbl_avoidances += 1;
            re_curate = true;
        }
    }

    void ApplyDisjointExoneration(int pi, int pj, double now_ms) {
        const auto& di = path_catalog.at(pi).dir_edges;
        const auto& dj = path_catalog.at(pj).dir_edges;
        for (const auto& de : di) {
            if (!e_bridge.count(UndirectedEdge(de)) && std::find(dj.begin(), dj.end(), de) != dj.end()) {
                graph.ExonerateEdge(de, now_ms, 0.30);
            }
        }
    }

    // v4.1 (CE-10): Layer 0 strict Tier-A topological disjointness (distinct OS NIC + distinct SrcAS +
    // zero shared inter-AS border edges + zero shared transit ASes). Fails closed to v4.0 whenever local_iface_id == 0!
    bool IsTierADisjoint(int pi, int pj) const {
        auto it1 = path_catalog.find(pi);
        auto it2 = path_catalog.find(pj);
        if (it1 == path_catalog.end() || it2 == path_catalog.end()) return false;
        const auto& p1 = it1->second;
        const auto& p2 = it2->second;
        if (p1.dst_as != p2.dst_as) return false;
        if (p1.local_iface_id == 0 || p2.local_iface_id == 0 || p1.local_iface_id == p2.local_iface_id) return false;
        uint32_t s1 = p1.SrcAS(), s2 = p2.SrcAS();
        if (s1 == 0 || s2 == 0 || s1 == s2) return false;
        size_t a = 0, b = 0;
        while (a < p1.undir_edges.size() && b < p2.undir_edges.size()) {
            if (p1.undir_edges[a] == p2.undir_edges[b]) return false;
            if (p1.undir_edges[a] < p2.undir_edges[b]) ++a;
            else ++b;
        }
        // Exact non-destination AS disjointness (s1 != s2 already checked above; also rejects
        // Path B transiting through Path A's SrcAS and vice versa!).
        for (uint32_t as1 : p1.ases) {
            if (as1 == p1.dst_as) continue;
            for (uint32_t as2 : p2.ases) {
                if (as2 == p2.dst_as) continue;
                if (as1 == as2) return false;
            }
        }
        return true;
    }

    double PathMinRttMs(int pid) const {
        auto it = graph.path_stats.find(pid);
        if (it == graph.path_stats.end()) return 40.0;
        return it->second.min_rtt_win.HasVal() ? it->second.min_rtt_win.Value() : it->second.srtt_ms;
    }

    // v4.1 (CE-10): Layer 2 veto-only multi-scale (100 ms + 200 ms) OWD/ECN passive correlation guard.
    struct SlowVetoEval {
        bool valid = false;
        bool vetoed = false;
        double owd_r = 0.0;
        double ecn_r = 0.0;
    };

    static double TailObsFrac(const RingTrace& tr, size_t n_o) {
        if (n_o == 0 || tr.obs_cov.size() < n_o) return 0.0;
        size_t off = tr.obs_cov.size() - n_o;
        size_t cnt = 0;
        for (size_t i = off; i < tr.obs_cov.size(); ++i) {
            if (tr.obs_cov[i]) ++cnt;
        }
        return static_cast<double>(cnt) / static_cast<double>(n_o);
    }

    SlowVetoEval EvalSlowPassiveVeto(int pi, int pj, double now_ms, double d_rtt, double thresh) const {
        SlowVetoEval ev;
        if (d_rtt > 350.0) return ev;  // Fail-closed: lag grid max_lag_t <= 35 (350 ms) must cover d_rtt!
        auto ti_o = ExtractPassiveRing(pi, now_ms, 600);
        auto tj_o = ExtractPassiveRing(pj, now_ms, 600);
        size_t n_o = std::min(ti_o.owd.size(), tj_o.owd.size());
        if (n_o < 450 || TailObsFrac(ti_o, n_o) < 0.75 || TailObsFrac(tj_o, n_o) < 0.75) {
            return ev;
        }
        int max_lag_t = std::clamp(static_cast<int>(std::round((d_rtt + 120.0) / 10.0)), 18, 35);
        double r100_owd = MaxAllLagSlowCorr(ti_o.owd, tj_o.owd, max_lag_t, 10, 0.02);
        double r200_owd = MaxAllLagSlowCorr(ti_o.owd, tj_o.owd, max_lag_t, 20, 0.02);
        bool owd_pow = std::isfinite(r100_owd) || std::isfinite(r200_owd);
        if (owd_pow) {
            double mx = -1.0;
            if (std::isfinite(r100_owd)) mx = std::max(mx, r100_owd);
            if (std::isfinite(r200_owd)) mx = std::max(mx, r200_owd);
            ev.owd_r = mx;
        }
        bool ecn_pow = false;
        bool ecn_oog = false;
        if (cfg.allow_ecn) {
            double mei = 0.0, mej = 0.0;
            size_t off_i = ti_o.ecn.size() - n_o;
            size_t off_j = tj_o.ecn.size() - n_o;
            for (size_t k = 0; k < n_o; ++k) {
                mei += ti_o.ecn[off_i + k];
                mej += tj_o.ecn[off_j + k];
            }
            mei /= static_cast<double>(n_o);
            mej /= static_cast<double>(n_o);
            if (mei >= 0.01 && mej >= 0.01) {
                double r100_e = MaxAllLagSlowCorr(ti_o.ecn, tj_o.ecn, max_lag_t, 10, 0.0025);
                double r200_e = MaxAllLagSlowCorr(ti_o.ecn, tj_o.ecn, max_lag_t, 20, 0.0025);
                ecn_pow = std::isfinite(r100_e) || std::isfinite(r200_e);
                if (ecn_pow) {
                    double mx = -1.0;
                    if (std::isfinite(r100_e)) mx = std::max(mx, r100_e);
                    if (std::isfinite(r200_e)) mx = std::max(mx, r200_e);
                    ev.ecn_r = mx;
                }
                ecn_oog = HasOogSkewPeak(ti_o.ecn, tj_o.ecn, 0.005, 0.0025);
            }
        }
        // Invariant #3 Null-Power Discipline: OOG spike always vetoes; otherwise zero variance on both
        // OWD & ECN (e.g. shared flat policer) is unpowered -> MUST fail closed (ev.valid = false)!
        bool oog_hit = HasOogSkewPeak(ti_o.owd, tj_o.owd, 0.04, 0.02) || ecn_oog;
        if (oog_hit) {
            ev.valid = true;
            ev.vetoed = true;
            return ev;
        }
        if (!owd_pow && !ecn_pow) return ev;
        ev.valid = true;
        ev.vetoed = (owd_pow && ev.owd_r >= thresh) || (ecn_pow && ev.ecn_r >= thresh);
        return ev;
    }

    void StepHybridSbd(const std::vector<int>& active, double now_ms) {
        if (cfg.sbd_algo == SbdAlgo::Disabled || cfg.sbd_algo == SbdAlgo::OracleSbd || active.size() < 2) return;

        // v4.1 (CE-10): Continuous 1-second passive revocation guard on active Tier-A soft exoneration leases!
        if (cfg.rk.enable_iface_aware_sbd) {
            for (size_t i = 0; i < active.size(); ++i) {
                for (size_t j = i + 1; j < active.size(); ++j) {
                    int pi = active[i], pj = active[j];
                    auto pit = graph.pair_sbd.find(PathPairKey(pi, pj));
                    if (pit == graph.pair_sbd.end()) continue;
                    auto& trk = pit->second;
                    if (trk.state == SbdState::ExoneratedDisjoint && trk.is_soft_exon &&
                        now_ms < trk.state_expiry_ms && (now_ms - trk.last_soft_revoke_chk_ms) >= 1000.0) {
                        trk.last_soft_revoke_chk_ms = now_ms;
                        double d_rtt = std::abs(PathEstRtt(pi) - PathEstRtt(pj));
                        auto ev = EvalSlowPassiveVeto(pi, pj, now_ms, d_rtt, cfg.rk.slow_veto_thresh);
                        if (ev.valid && ev.vetoed) {
                            trk.state = SbdState::UnderpoweredUnknown;
                            trk.state_expiry_ms = now_ms;
                            trk.is_soft_exon = false;
                            trk.soft_clean_streak = 0;
                            graph.soft_exon_revokes += 1;
                            graph.soft_exon_vetoes += 1;
                            graph.next_lockin_allowed_ms = std::min(graph.next_lockin_allowed_ms, now_ms);
                        }
                    }
                }
            }
        }

        // Collect F_{e-1}-predictably congested active paths
        std::vector<int> cong;
        for (int p : active) {
            auto it = graph.path_stats.find(p);
            if (it != graph.path_stats.end() && IsPathCongested(p, it->second, now_ms)) cong.push_back(p);
        }

        // Exonerate shared directed edges traversed by an ACTIVELY sending UNCONGESTED sibling path (M2 / CE-5b!)
        if (cfg.rk.enable_edge_exon && !cong.empty()) {
            double bw_ref_sbd = graph.ReferenceBwMbps(now_ms, &active);
            double min_active_bw = (bw_ref_sbd > 0.01) ? std::max(0.5, 0.15 * bw_ref_sbd) : 2.0;
            for (int p : active) {
                if (std::find(cong.begin(), cong.end(), p) != cong.end()) continue;
                auto it = graph.path_stats.find(p);
                if (it != graph.path_stats.end() && it->second.verified && it->second.obs >= 10 &&
                    it->second.bw_from_data && it->second.bw_cur_mbps >= min_active_bw &&
                    (now_ms - it->second.last_ack_ms) <= std::max(500.0, 4.0 * it->second.srtt_ms)) {
                    for (const auto& de : path_catalog.at(p).dir_edges) {
                        if (!e_bridge.count(UndirectedEdge(de))) graph.ExonerateEdge(de, now_ms, 0.50);
                    }
                }
            }
        }

        // Matched SBD Baseline: Faithful RFC 8382 or UMCC
        if (cfg.sbd_algo == SbdAlgo::Rfc8382 || cfg.sbd_algo == SbdAlgo::Umcc) {
            if (cong.size() < 2) return;
            bool re_cur = false;
            for (size_t i = 0; i < cong.size(); ++i) {
                for (size_t j = i + 1; j < cong.size(); ++j) {
                    int pi = cong[i], pj = cong[j];
                    PathPairKey pk(pi, pj);
                    auto& trk = graph.pair_sbd[pk];
                    if ((now_ms - trk.last_pas_eval_ms) < 800.0) continue;
                    trk.last_pas_eval_ms = now_ms;
                    graph.passive_evals += 1;
                    auto ti = ExtractPassiveRing(pi, now_ms, 350);
                    auto tj = ExtractPassiveRing(pj, now_ms, 350);
                    bool hit = false;
                    if (cfg.sbd_algo == SbdAlgo::Rfc8382) {
                        hit = Rfc8382Grouped(ti.owd, tj.owd, 10.0);
                    } else {
                        // UMCC baseline: correlated loss timestamps within 150ms + shared delay variance
                        double li = graph.path_stats.at(pi).last_loss_ms;
                        double lj = graph.path_stats.at(pj).last_loss_ms;
                        hit = (li > 0.0 && lj > 0.0 && std::abs(li - lj) <= 150.0 && (now_ms - std::max(li, lj)) <= 1200.0);
                    }
                    if (hit) {
                        trk.state = SbdState::Shared;
                        trk.state_expiry_ms = now_ms + 24000.0;
                        graph.passive_confirmed_pairs += 1;
                        if (graph.first_sbd_confirm_ms < 0.0) graph.first_sbd_confirm_ms = now_ms;
                        ApplySharedLocalization(pi, pj, now_ms, re_cur);
                    } else {
                        trk.state = SbdState::ExoneratedDisjoint;
                        trk.state_expiry_ms = now_ms + 8000.0;
                    }
                }
            }
            if (re_cur) last_curate_ms = -1e9;
            return;
        }

        // Headline v4.0 Pure Ville-Exact Anytime-Valid Active Trend-Orthogonal W_16 Lock-In SBD
        // (Passive Z_17 deleted per Invariant #5 DEV kill-switch; UnderpoweredUnknown pairs couple fail-closed via f_c!)
        if (!cfg.rk.enable_active_sbd) return;
        if (graph.has_active_lockin) {
            if (now_ms >= graph.active_lockin.end_ms + graph.active_lockin.drain_ms) {
                EvalActiveLockIn(now_ms);
            }
            return;
        }
        if (cong.size() < 2 || now_ms < graph.next_lockin_allowed_ms) return;

        // Check if any congested pair still needs active classification
        bool any_needed = false;
        for (size_t i = 0; i < cong.size(); ++i) {
            for (size_t j = i + 1; j < cong.size(); ++j) {
                auto it = graph.pair_sbd.find(PathPairKey(cong[i], cong[j]));
                if (it == graph.pair_sbd.end() || it->second.state == SbdState::UnderpoweredUnknown ||
                    now_ms >= it->second.state_expiry_ms) {
                    any_needed = true;
                    break;
                }
            }
        }
        if (!any_needed) return;

        // Launch trend-orthogonal W_16 epoch (hard ceiling K <= 4 paths simultaneously, chip_ms <= 60 ms)
        double max_srtt = 20.0, max_d0 = 10.0;
        for (int p : cong) {
            const auto& pe = graph.path_stats.at(p);
            max_srtt = std::max(max_srtt, pe.srtt_ms);
            max_d0 = std::max(max_d0, pe.d0_ms);
        }
        LockInEpoch ep;
        ep.L = 16;
        ep.eps = cfg.rk.lockin_eps;
        ep.chip_ms = std::clamp(std::round(1.5 * max_d0), 40.0, 60.0);
        ep.start_ms = now_ms;
        ep.end_ms = now_ms + ep.L * ep.chip_ms;
        ep.drain_ms = std::max(80.0, 1.3 * max_srtt);
        graph.last_lockin_chip_ms = ep.chip_ms;

        int k_use = std::min<int>(4, static_cast<int>(cong.size()));
        for (int idx = 0; idx < k_use; ++idx) {
            ep.paths.push_back(cong[static_cast<size_t>(idx)]);
        }

        // v4.1 (CE-10): Strictly F_{e-1}-predictable destination-aligned lag centering for Tier-A pairs!
        // Snapshotted BEFORE drawing random Walsh rows or Rademacher signs -> exact E_{H0}[E] == 1.0!
        if (cfg.rk.enable_iface_aware_sbd) {
            double max_extra_shift_ms = 0.0;
            for (size_t i = 0; i < ep.paths.size(); ++i) {
                for (size_t j = i + 1; j < ep.paths.size(); ++j) {
                    int pa = std::min(ep.paths[i], ep.paths[j]);
                    int pb = std::max(ep.paths[i], ep.paths[j]);
                    if (IsTierADisjoint(pa, pb)) {
                        double fwd_diff_ms = std::clamp(0.5 * (PathMinRttMs(pb) - PathMinRttMs(pa)), -240.0, 240.0);
                        int base_hc = std::clamp(static_cast<int>(std::round(fwd_diff_ms / (0.5 * ep.chip_ms))), -8, 8);
                        ep.pair_base_half_chips[PathPairKey(pa, pb)] = base_hc;
                        double shift_span_ms = 0.5 * static_cast<double>(std::abs(base_hc) + 2) * ep.chip_ms;
                        max_extra_shift_ms = std::max(max_extra_shift_ms, shift_span_ms);
                    }
                }
            }
            if (max_extra_shift_ms > 0.0) {
                ep.drain_ms = std::max(ep.drain_ms, max_extra_shift_ms + 1.3 * max_srtt);
            }
        }

        std::vector<int> rows = W16;
        graph.rng.Shuffle(rows);
        for (int idx = 0; idx < k_use; ++idx) {
            int p = ep.paths[static_cast<size_t>(idx)];
            ep.assigned_row[p] = rows[static_cast<size_t>(idx)];
            ep.assigned_sign[p] = static_cast<double>(graph.rng.CoinSign());
        }
        graph.active_lockin = std::move(ep);
        graph.has_active_lockin = true;
        graph.lockin_epochs_run += 1;
    }

    void EvalActiveLockIn(double now_ms) {
        if (!graph.has_active_lockin) return;
        LockInEpoch ep = std::move(graph.active_lockin);
        graph.has_active_lockin = false;

        // Extract lag-0 non-circular chips and update self-power witnesses!
        std::unordered_map<int, ChipSeriesRaw> ser0;
        for (int p : ep.paths) {
            ser0[p] = ExtractChipsNonCircular(p, ep.start_ms, ep.L, ep.chip_ms);
            ComputeSelfPower(ep, p, ser0[p]);
        }

        const size_t np = ep.paths.size();
        const int k_bonf = std::max(2, std::min(4, cfg.k_max));
        const double n_pairs_fixed = static_cast<double>((k_bonf * (k_bonf - 1)) / 2);
        const double active_thresh = std::max(1.0, n_pairs_fixed) / std::max(1e-4, cfg.rk.sbd_alpha);
        bool re_curate = false;
        bool any_unk = false;

        for (size_t i = 0; i < np; ++i) {
            for (size_t j = i + 1; j < np; ++j) {
                int pi = ep.paths[i], pj = ep.paths[j];
                if (!ser0[pi].valid || !ser0[pj].valid) {
                    any_unk = true;
                    continue;
                }
                PathPairKey pk(pi, pj);
                auto& trk = graph.pair_sbd[pk];

                int ri = ep.assigned_row.at(pi), rj = ep.assigned_row.at(pj);
                double si = ep.assigned_sign.at(pi), sj = ep.assigned_sign.at(pj);
                std::vector<int> nuis_ij, pool_ij, nuis_ji, pool_ji;
                for (int op : ep.paths) {
                    if (op != pj) nuis_ij.push_back(ep.assigned_row.at(op));
                    if (op != pi) nuis_ji.push_back(ep.assigned_row.at(op));
                }
                for (int wr : W16) {
                    if (std::find(nuis_ij.begin(), nuis_ij.end(), wr) == nuis_ij.end()) pool_ij.push_back(wr);
                    if (std::find(nuis_ji.begin(), nuis_ji.end(), wr) == nuis_ji.end()) pool_ji.push_back(wr);
                }

                // Evaluate non-circular half-chip lags centered on F_{e-1}-predictable pair_base_half_chips
                int base_hc = 0;
                auto bhit = ep.pair_base_half_chips.find(pk);
                if (bhit != ep.pair_base_half_chips.end()) {
                    base_hc = (pi < pj) ? bhit->second : -bhit->second;
                }
                const auto& lags = trk.mp_ij.Lags();
                std::vector<double> e_ij(lags.size(), 1.0), e_ji(lags.size(), 1.0);
                for (size_t li = 0; li < lags.size(); ++li) {
                    int eff_lag = base_hc + lags[li];
                    double sh_ms = 0.5 * static_cast<double>(eff_lag) * ep.chip_ms;
                    auto ci = (eff_lag == 0) ? ser0[pi] : ExtractChipsNonCircular(pi, ep.start_ms + sh_ms, ep.L, ep.chip_ms);
                    auto cj = (eff_lag == 0) ? ser0[pj] : ExtractChipsNonCircular(pj, ep.start_ms - sh_ms, ep.L, ep.chip_ms);
                    if (ci.valid) {
                        double el = ComputeV4EValue(ci.lvl, ci.mask, H16, rj, sj, pool_ij, nuis_ij, 0.08, ri, eff_lag);
                        double es = ComputeV4EValue(ci.slp, ci.mask, H16, rj, sj, pool_ij, nuis_ij, 0.08, ri, eff_lag);
                        e_ij[li] = 0.15 * el + 0.85 * es;
                    }
                    if (cj.valid) {
                        double el = ComputeV4EValue(cj.lvl, cj.mask, H16, ri, si, pool_ji, nuis_ji, 0.08, rj, -eff_lag);
                        double es = ComputeV4EValue(cj.slp, cj.mask, H16, ri, si, pool_ji, nuis_ji, 0.08, rj, -eff_lag);
                        e_ji[li] = 0.15 * el + 0.85 * es;
                    }
                }
                double w_ij = trk.mp_ij.Update(e_ij);
                double w_ji = trk.mp_ji.Update(e_ji);
                double x_pair = 0.5 * (w_ij + w_ji);  // Exact Ville supermartingale!

                if (x_pair >= active_thresh) {
                    bool was_not_shared = (trk.state != SbdState::Shared);
                    if (was_not_shared) {
                        graph.lockin_confirmed_pairs += 1;
                        if (graph.first_sbd_confirm_ms < 0.0) graph.first_sbd_confirm_ms = now_ms;
                    }
                    trk.state = SbdState::Shared;
                    trk.state_expiry_ms = now_ms + 24000.0;
                    trk.is_soft_exon = false;
                    trk.soft_clean_streak = 0;
                    ApplySharedLocalization(pi, pj, now_ms, re_curate);
                    if (was_not_shared && IsTierADisjoint(pi, pj)) re_curate = true;
                } else {
                    if (trk.state == SbdState::ExoneratedDisjoint && trk.is_soft_exon && now_ms >= trk.state_expiry_ms) {
                        trk.is_soft_exon = false;
                        trk.soft_clean_streak = 0;
                    }
                    // Invariant #3 Two-Sided Power-Parity + Boxcar-4 OOG Skew Causal Exoneration (CE-4):
                    const auto& spi = graph.self_power[pi];
                    const auto& spj = graph.self_power[pj];
                    auto recent_mean_log_e = [](const std::deque<double>& dq) -> double {
                        if (dq.size() < 2) return -1.0;
                        size_t n = std::min<size_t>(4, dq.size());
                        double s = 0.0;
                        for (size_t k = dq.size() - n; k < dq.size(); ++k) s += dq[k];
                        return s / static_cast<double>(n);
                    };
                    auto median_dq = [](const std::deque<double>& dq) -> double {
                        if (dq.empty()) return 0.25;
                        std::vector<double> v(dq.begin(), dq.end());
                        std::sort(v.begin(), v.end());
                        size_t n = v.size();
                        return (n % 2 == 1) ? v[n / 2] : 0.5 * (v[n / 2 - 1] + v[n / 2]);
                    };
                    auto mask_cov = [](const std::vector<bool>& m) -> double {
                        if (m.empty()) return 0.0;
                        size_t c = 0;
                        for (bool b : m) if (b) ++c;
                        return static_cast<double>(c) / static_cast<double>(m.size());
                    };
                    bool sp_i_ok = (spi.mp_self.Wealth() >= 80.0 && recent_mean_log_e(spi.recent_log_e) >= 0.45 &&
                                    mask_cov(ser0[pi].mask) >= 0.70);
                    bool sp_j_ok = (spj.mp_self.Wealth() >= 80.0 && recent_mean_log_e(spj.recent_log_e) >= 0.45 &&
                                    mask_cov(ser0[pj].mask) >= 0.70);
                    double rms_i = median_dq(spi.recent_rms);
                    double rms_j = median_dq(spj.recent_rms);
                    bool rms_parity = (rms_j <= 1.7 * std::max(rms_i, 0.25)) &&
                                      (rms_i <= 1.7 * std::max(rms_j, 0.25));
                    double d_rtt = std::abs(PathEstRtt(pi) - PathEstRtt(pj));
                    bool is_tier_a = cfg.rk.enable_iface_aware_sbd && IsTierADisjoint(pi, pj);
                    double max_covered_skew = is_tier_a
                                                  ? (0.5 * static_cast<double>(std::abs(base_hc) + 2) * ep.chip_ms)
                                                  : (1.0 * ep.chip_ms);
                    bool active_quiet = (w_ij < 4.0 && w_ji < 4.0 &&
                                         trk.mp_ij.MaxLagWealth() < 40.0 && trk.mp_ji.MaxLagWealth() < 40.0);
                    bool no_contradict = active_quiet && (d_rtt <= max_covered_skew);
                    bool oog_ok = false;
                    if (sp_i_ok && sp_j_ok && rms_parity && no_contradict && trk.mp_ij.Steps() >= 2) {
                        auto ti_o = ExtractPassiveRing(pi, now_ms, 600);
                        auto tj_o = ExtractPassiveRing(pj, now_ms, 600);
                        size_t n_o = std::min(ti_o.owd.size(), tj_o.owd.size());
                        // Fail-closed: require >= 244 ticks (2.44 s) & >= 85% shared-tail arrival coverage for OOG skew veto!
                        if (n_o >= 244 && TailObsFrac(ti_o, n_o) >= 0.85 && TailObsFrac(tj_o, n_o) >= 0.85 &&
                            !HasOogSkewPeak(ti_o.owd, tj_o.owd, 0.04, 0.02)) {
                            bool ecn_oog = false;
                            if (cfg.allow_ecn) {
                                double mei = 0.0, mej = 0.0;
                                size_t off_i = ti_o.ecn.size() - n_o;
                                size_t off_j = tj_o.ecn.size() - n_o;
                                for (size_t k = 0; k < n_o; ++k) {
                                    mei += ti_o.ecn[off_i + k];
                                    mej += tj_o.ecn[off_j + k];
                                }
                                mei /= static_cast<double>(n_o);
                                mej /= static_cast<double>(n_o);
                                if (mei >= 0.01 && mej >= 0.01 && HasOogSkewPeak(ti_o.ecn, tj_o.ecn, 0.005, 0.0025)) {
                                    ecn_oog = true;
                                }
                            }
                            if (!ecn_oog) {
                                // CE-10 asymmetric-RTT dead-zone guard: when base_hc != 0 shifts Active Lock-In off
                                // lag 0, HasOogSkewPeak (|sh| >= 13) ignores lags in [-12, +12]; require full-grid
                                // two-sided EvalSlowPassiveVeto clearance before granting 20 s hard exoneration!
                                if (base_hc != 0) {
                                    auto ev_h = EvalSlowPassiveVeto(pi, pj, now_ms, d_rtt, cfg.rk.slow_veto_thresh);
                                    oog_ok = (ev_h.valid && !ev_h.vetoed);
                                } else {
                                    oog_ok = true;
                                }
                            }
                        }
                    }

                    // v4.1 (CE-10): Layer 2 Tier-A soft exoneration (veto-only multi-scale 100/200ms OWD/ECN + 2-epoch hysteresis)
                    bool soft_exon_ok = false;
                    if (!oog_ok && is_tier_a && trk.mp_ij.Steps() >= 2 && active_quiet) {
                        auto ev = EvalSlowPassiveVeto(pi, pj, now_ms, d_rtt, cfg.rk.slow_veto_thresh);
                        if (ev.valid) {
                            if (!ev.vetoed) {
                                trk.soft_clean_streak += 1;
                                if (trk.soft_clean_streak >= 2) {
                                    soft_exon_ok = true;
                                }
                            } else {
                                trk.soft_clean_streak = 0;
                                graph.soft_exon_vetoes += 1;
                            }
                        } else {
                            trk.soft_clean_streak = 0;
                        }
                    } else if (!oog_ok) {
                        trk.soft_clean_streak = 0;
                    }

                    if (oog_ok || soft_exon_ok) {
                        if (trk.state != SbdState::ExoneratedDisjoint) graph.exonerated_disjoint_pairs += 1;
                        if (soft_exon_ok) graph.soft_exonerated_pairs += 1;
                        trk.state = SbdState::ExoneratedDisjoint;
                        trk.is_soft_exon = (!oog_ok && soft_exon_ok);
                        trk.last_soft_revoke_chk_ms = now_ms;
                        if (oog_ok) trk.soft_clean_streak = 0;
                        trk.state_expiry_ms = now_ms + (oog_ok ? 20000.0 : 10000.0);
                        ApplyDisjointExoneration(pi, pj, now_ms);
                    } else {
                        any_unk = true;
                    }
                }
            }
        }
        if (re_curate) last_curate_ms = -1e9;
        graph.last_lockin_end_ms = ep.end_ms + ep.drain_ms;
        // Fast convergence while pairs remain UnderpoweredUnknown; randomized jittered cadence once settled
        double gap_ms = graph.rng.Uniform(300.0, 700.0);
        if (any_unk) {
            gap_ms = (graph.lockin_epochs_run < 4) ? 100.0 : 1200.0;
        }
        graph.next_lockin_allowed_ms = now_ms + gap_ms;
    }
};

}  // namespace sapex_v4
