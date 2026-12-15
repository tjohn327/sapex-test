// Standalone C++20 cross-language parity trace driver for ns3/sapex_v4_core.h.
// Compile: g++ -O2 -std=c++20 -I ns3 ns3/sapex_v4_trace_driver.cc -o /tmp/sapex_v4_cpp_driver

#include "sapex_v4_core.h"

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

using namespace sapex_v4;

static double ParseDoubleOrNaN(const std::string& s) {
    if (s == "nan" || s == "NaN" || s == "NAN") return std::numeric_limits<double>::quiet_NaN();
    if (s == "inf" || s == "+inf" || s == "INF") return std::numeric_limits<double>::infinity();
    return std::stod(s);
}

static CcEngineType MapEngine(int code) {
    switch (code) {
        case 1: return CcEngineType::SapexV4_ExtOlia;
        case 2: return CcEngineType::MPQUIC_OLIA;
        case 3: return CcEngineType::MP_BBRv3_Uncoupled;
        case 4: return CcEngineType::MP_BALIA;
        case 5: return CcEngineType::MP_WVegas;
        case 6: return CcEngineType::Prague_MP;
        case 7: return CcEngineType::Draft_BBRv3_SP;
        case 8: return CcEngineType::LeoCC_SP;
        default: return CcEngineType::SapexV4_Cluster;
    }
}

static TrafficClass MapTrafficClass(int code) {
    switch (code) {
        case 1: return TrafficClass::Interactive;
        case 2: return TrafficClass::RealtimeMedia;
        case 3: return TrafficClass::Bulk;
        case 4: return TrafficClass::Scavenger;
        case 5: return TrafficClass::ConstantRate;
        default: return TrafficClass::Auto;
    }
}

static void PrintNum(double v) {
    if (std::isnan(v) || std::isinf(v)) std::cout << "null";
    else std::cout << std::setprecision(10) << v;
}

int main() {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);

    std::unique_ptr<SapexV4Controller> ctrl;
    std::vector<ScionPathInfo> pending_paths;
    std::vector<ProbeOrder> last_probes;
    int last_silence = -1;

    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.empty() || line[0] == '#') continue;
        std::istringstream iss(line);
        std::string cmd;
        iss >> cmd;
        if (cmd == "CFG") {
            int eng, tc, k_max, cand_cap, rx_ts, ecn, coop, l4s, scmp;
            uint32_t seed;
            iss >> eng >> tc >> k_max >> cand_cap >> rx_ts >> ecn >> coop >> l4s >> scmp >> seed;
            ControllerConfig cfg;
            cfg.cc_engine = MapEngine(eng);
            cfg.traffic_class = MapTrafficClass(tc);
            cfg.k_max = k_max;
            cfg.candidate_cap = cand_cap;
            cfg.allow_rx_ts = (rx_ts != 0);
            cfg.allow_ecn = (ecn != 0);
            cfg.allow_peer_coop = (coop != 0);
            cfg.l4s_capable = (l4s != 0);
            cfg.enable_scmp = (scmp != 0);
            cfg.seed = seed;
            ctrl = std::make_unique<SapexV4Controller>(cfg);
            pending_paths.clear();
            last_probes.clear();
            last_silence = -1;
        } else if (cmd == "PATH") {
            ScionPathInfo pi;
            std::string exp_s;
            int n_edges = 0;
            iss >> pi.path_id >> pi.dst_as >> exp_s >> pi.static_latency_ms >> pi.static_bw_mbps >> pi.mtu >> n_edges;
            double exp_v = ParseDoubleOrNaN(exp_s);
            pi.expiry_ms = (exp_v < 0.0) ? std::numeric_limits<double>::infinity() : exp_v;
            for (int i = 0; i < n_edges; ++i) {
                ScionEdge e;
                iss >> e.as_u >> e.if_u >> e.as_v >> e.if_v;
                pi.dir_edges.push_back(e);
            }
            pending_paths.push_back(std::move(pi));
        } else if (cmd == "END_PATHS") {
            ctrl->SetPaths(pending_paths);
            pending_paths.clear();
        } else if (cmd == "TICK") {
            double now_ms, cbr_demand;
            int is_cbr, has_dl, n_sfs;
            uint32_t rwnd_pkts, pkt_bytes;
            uint64_t sent_pkts, rem_pkts, shadow_bytes;
            iss >> now_ms >> is_cbr >> has_dl >> cbr_demand >> rwnd_pkts >> pkt_bytes
                >> sent_pkts >> rem_pkts >> shadow_bytes >> n_sfs;
            std::unordered_map<int, SubflowRuntime> sfs;
            for (int i = 0; i < n_sfs; ++i) {
                int pid;
                SubflowRuntime r;
                iss >> pid >> r.inflight >> r.max_cwnd >> r.pkt_bytes >> r.srtt_ms
                    >> r.min_rtt_ms >> r.latest_rtt_ms >> r.total_acked >> r.delivery_rate_b_ms;
                sfs[pid] = r;
            }
            last_probes = ctrl->SelectPathWeights(now_ms, is_cbr != 0, has_dl != 0, cbr_demand,
                                                  rwnd_pkts, pkt_bytes, sent_pkts, rem_pkts, shadow_bytes, sfs);
            if (is_cbr != 0) {
                (void)ctrl->GetCbrRateScale(now_ms, true, has_dl != 0);
            }
        } else if (cmd == "ACK") {
            int pid, ecn, is_sh, is_cbr, has_dl, n_sfs;
            double now_ms, rtt_ms, pair_bw, tx_ms;
            std::string owd_s;
            uint32_t pkt_bytes, rwnd_pkts, acked_pkts;
            uint64_t sent_pkts, rem_pkts;
            iss >> pid >> now_ms >> rtt_ms >> owd_s >> ecn >> pkt_bytes >> pair_bw >> tx_ms
                >> is_sh >> is_cbr >> has_dl >> rwnd_pkts >> sent_pkts >> rem_pkts >> acked_pkts >> n_sfs;
            std::unordered_map<int, SubflowRuntime> sfs;
            for (int i = 0; i < n_sfs; ++i) {
                int spid;
                SubflowRuntime r;
                iss >> spid >> r.inflight >> r.max_cwnd >> r.pkt_bytes >> r.srtt_ms
                    >> r.min_rtt_ms >> r.latest_rtt_ms >> r.total_acked >> r.delivery_rate_b_ms;
                sfs[spid] = r;
            }
            SubflowRuntime sf = sfs.count(pid) ? sfs[pid] : SubflowRuntime{};
            ctrl->OnAck(pid, now_ms, rtt_ms, ParseDoubleOrNaN(owd_s), ecn != 0, pkt_bytes,
                        pair_bw, tx_ms, is_sh != 0, is_cbr != 0, has_dl != 0, rwnd_pkts,
                        sent_pkts, rem_pkts, sf, sfs, acked_pkts);
        } else if (cmd == "LOSS") {
            int pid, is_cbr, has_dl;
            double now_ms, tx_ms;
            uint32_t pkt_bytes;
            uint64_t sent_pkts, rem_pkts;
            iss >> pid >> now_ms >> tx_ms >> pkt_bytes >> is_cbr >> has_dl >> sent_pkts >> rem_pkts;
            ctrl->OnLoss(pid, now_ms, tx_ms, pkt_bytes, is_cbr != 0, has_dl != 0, sent_pkts, rem_pkts);
        } else if (cmd == "SILENCE") {
            int pid;
            double now_ms;
            uint32_t pkt_bytes;
            iss >> pid >> now_ms >> pkt_bytes;
            last_silence = ctrl->OnPathSilence(pid, now_ms, pkt_bytes) ? 1 : 0;
        } else if (cmd == "SNAP") {
            double now_ms;
            iss >> now_ms;
            std::cout << "{\"anchor\":" << ctrl->anchor_id << ",\"ws\":[";
            for (size_t i = 0; i < ctrl->working_set.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << ctrl->working_set[i];
            }
            std::cout << "],\"weights\":{";
            std::vector<int> wkeys;
            for (const auto& kv : ctrl->weights) wkeys.push_back(kv.first);
            std::sort(wkeys.begin(), wkeys.end());
            for (size_t i = 0; i < wkeys.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "\"" << wkeys[i] << "\":";
                PrintNum(ctrl->weights[wkeys[i]]);
            }
            std::cout << "},\"cc\":{";
            std::vector<int> ckeys;
            for (const auto& kv : ctrl->cc_state) ckeys.push_back(kv.first);
            std::sort(ckeys.begin(), ckeys.end());
            for (size_t i = 0; i < ckeys.size(); ++i) {
                if (i) std::cout << ",";
                const auto& st = ctrl->cc_state[ckeys[i]];
                double shift_ms = -1.0;
                auto pit = ctrl->graph.path_stats.find(ckeys[i]);
                if (pit != ctrl->graph.path_stats.end() && pit->second.shift_detected_ms > 0.0) {
                    shift_ms = pit->second.shift_detected_ms;
                }
                std::cout << "\"" << ckeys[i] << "\":[";
                PrintNum(st.cwnd); std::cout << ",";
                PrintNum(st.rate_b_ms); std::cout << ",";
                std::cout << (st.l4s_fallback ? 1 : 0) << ",";
                std::cout << (st.p3_guard.exonerated ? 1 : 0) << ",";
                PrintNum(ctrl->GetPacingModFactor(ckeys[i], now_ms)); std::cout << ",";
                PrintNum(shift_ms);
                std::cout << "]";
            }
            std::cout << "},\"probes\":[";
            for (size_t i = 0; i < last_probes.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "[" << last_probes[i].path_id << "," << (last_probes[i].packet_pair ? 1 : 0) << "]";
            }
            double mp_pas_max = 0.0;
            for (const auto& kv : ctrl->graph.pair_sbd) {
                double w = kv.second.mp_pas.Wealth();
                if (w > mp_pas_max) mp_pas_max = w;
            }
            size_t bw_upper_cnt = 0;
            for (const auto& kv : ctrl->graph.edge_beliefs) {
                if (std::isfinite(kv.second.bw_upper)) ++bw_upper_cnt;
            }
            std::cout << "],\"sbd\":[" << ctrl->graph.lockin_epochs_run
                      << "," << ctrl->graph.lockin_confirmed_pairs
                      << "," << ctrl->graph.passive_confirmed_pairs
                      << "," << ctrl->graph.exonerated_disjoint_pairs
                      << "," << ctrl->graph.sbd_sbl_avoidances
                      << "," << ctrl->graph.passive_evals
                      << "],\"mp_pas_max\":";
            PrintNum(mp_pas_max);
            std::cout << ",\"bw_upper_cnt\":" << bw_upper_cnt
                      << ",\"cbr_scale\":";
            PrintNum(ctrl->cb_scale);
            std::cout << ",\"strat_n\":" << ctrl->stratified_ids.size() << ",\"strat_head\":[";
            size_t sh_n = std::min<size_t>(16, ctrl->stratified_ids.size());
            for (size_t i = 0; i < sh_n; ++i) {
                if (i) std::cout << ",";
                std::cout << ctrl->stratified_ids[i];
            }
            std::cout << "],\"silence\":" << last_silence << "}\n";
        }
    }
    return 0;
}
