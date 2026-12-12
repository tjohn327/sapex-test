// Standalone C++20 cross-language parity trace driver for ns3/sapex_v3_core.h.
// Compile: g++ -O2 -std=c++20 -I ns3 ns3/sapex_v3_trace_driver.cc -o /tmp/sapex_v3_cpp_driver

#include "sapex_v3_core.h"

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

using namespace sapex_v3;

static double ParseDoubleOrNaN(const std::string& s) {
    if (s == "nan" || s == "NaN" || s == "NAN") {
        return std::numeric_limits<double>::quiet_NaN();
    }
    if (s == "inf" || s == "+inf" || s == "INF") {
        return std::numeric_limits<double>::infinity();
    }
    return std::stod(s);
}

static CcEngineType MapEngine(int code) {
    switch (code) {
        case 1: return CcEngineType::V3_ExtOliaAdapter;
        case 2: return CcEngineType::MPQUIC_OLIA;
        default: return CcEngineType::P1_MPBBRv3Q;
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

static CoexistenceProfile MapCoex(int code) {
    switch (code) {
        case 1: return CoexistenceProfile::CubicStrict;
        case 2: return CoexistenceProfile::BbrCompetitive;
        default: return CoexistenceProfile::Auto;
    }
}

static void PrintNum(double v) {
    if (std::isnan(v) || std::isinf(v)) {
        std::cout << "null";
    } else {
        std::cout << std::setprecision(12) << v;
    }
}

int main() {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);

    std::unique_ptr<SapexV3Controller> ctrl;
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
            int eng, tc, coex, k_max, cand_cap, rx_ts, ecn, coop, l4s, lockin, scmp;
            uint32_t seed;
            iss >> eng >> tc >> coex >> k_max >> cand_cap >> rx_ts >> ecn >> coop >> l4s >> lockin >> scmp >> seed;
            ControllerConfig cfg;
            cfg.cc_engine = MapEngine(eng);
            cfg.traffic_class = MapTrafficClass(tc);
            cfg.coex_profile = MapCoex(coex);
            cfg.k_max = k_max;
            cfg.candidate_cap = cand_cap;
            cfg.allow_rx_ts = (rx_ts != 0);
            cfg.allow_ecn = (ecn != 0);
            cfg.allow_peer_coop = (coop != 0);
            cfg.l4s_capable = (l4s != 0);
            cfg.enable_lockin = (lockin != 0);
            cfg.enable_scmp = (scmp != 0);
            cfg.seed = seed;
            ctrl = std::make_unique<SapexV3Controller>(cfg);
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
                SubflowRuntime sf;
                iss >> pid >> sf.inflight >> sf.max_cwnd >> sf.pkt_bytes
                    >> sf.srtt_ms >> sf.min_rtt_ms >> sf.latest_rtt_ms >> sf.total_acked >> sf.delivery_rate_b_ms;
                sfs[pid] = sf;
            }
            last_probes = ctrl->SelectPathWeights(
                now_ms, is_cbr != 0, has_dl != 0, cbr_demand, rwnd_pkts, pkt_bytes,
                sent_pkts, rem_pkts, shadow_bytes, sfs);
        } else if (cmd == "ACK") {
            int pid, ecn, is_sh, is_cbr, has_dl, n_all;
            double now_ms, rtt_ms, pair_bw, tx_ms;
            std::string owd_s;
            uint32_t pkt_bytes, rwnd_pkts, acked_pkts;
            uint64_t sent_pkts, rem_pkts;
            SubflowRuntime sf;
            iss >> pid >> now_ms >> rtt_ms >> owd_s >> ecn >> pkt_bytes >> pair_bw >> tx_ms
                >> is_sh >> is_cbr >> has_dl >> rwnd_pkts >> sent_pkts >> rem_pkts >> acked_pkts
                >> sf.inflight >> sf.max_cwnd >> sf.pkt_bytes >> sf.srtt_ms >> sf.min_rtt_ms
                >> sf.latest_rtt_ms >> sf.total_acked >> sf.delivery_rate_b_ms >> n_all;
            double rel_owd = ParseDoubleOrNaN(owd_s);
            std::unordered_map<int, SubflowRuntime> all_sfs;
            for (int i = 0; i < n_all; ++i) {
                int q;
                SubflowRuntime osf;
                iss >> q >> osf.inflight >> osf.max_cwnd >> osf.pkt_bytes
                    >> osf.srtt_ms >> osf.min_rtt_ms >> osf.latest_rtt_ms >> osf.total_acked >> osf.delivery_rate_b_ms;
                all_sfs[q] = osf;
            }
            ctrl->OnAck(pid, now_ms, rtt_ms, rel_owd, ecn != 0, pkt_bytes, pair_bw, tx_ms,
                        is_sh != 0, is_cbr != 0, has_dl != 0, rwnd_pkts, sent_pkts, rem_pkts,
                        sf, all_sfs, acked_pkts);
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
        } else if (cmd == "SCMP") {
            ScionEdge ue;
            double now_ms;
            iss >> ue.as_u >> ue.if_u >> ue.as_v >> ue.if_v >> now_ms;
            ctrl->OnScmpInterfaceDown(UndirectedEdge(ue), now_ms);
        } else if (cmd == "PROBE_TIMEOUT") {
            int pid;
            iss >> pid;
            ctrl->OnShadowProbeTimeout(pid);
        } else if (cmd == "SNAP") {
            std::string tag;
            double now_ms;
            int is_cbr, has_dl, fwd_pid;
            iss >> tag >> now_ms >> is_cbr >> has_dl >> fwd_pid;
            double cbr_scale = ctrl->GetCbrRateScale(now_ms, is_cbr != 0, has_dl != 0);
            int ret_path = (fwd_pid >= 0) ? ctrl->ChooseCleanReturnPath(fwd_pid, now_ms) : -1;

            std::cout << "{\"tag\":\"" << tag << "\",\"ws\":[";
            for (size_t i = 0; i < ctrl->working_set.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << ctrl->working_set[i];
            }
            std::cout << "],\"weights\":[";
            std::vector<std::pair<int, double>> ws_vec(ctrl->weights.begin(), ctrl->weights.end());
            std::sort(ws_vec.begin(), ws_vec.end());
            for (size_t i = 0; i < ws_vec.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "[" << ws_vec[i].first << ",";
                PrintNum(ws_vec[i].second);
                std::cout << "]";
            }
            std::cout << "],\"cc\":[";
            std::vector<int> cc_ids;
            for (const auto& kv : ctrl->cc_state) cc_ids.push_back(kv.first);
            std::sort(cc_ids.begin(), cc_ids.end());
            for (size_t i = 0; i < cc_ids.size(); ++i) {
                int p = cc_ids[i];
                const auto& ce = ctrl->cc_state.at(p);
                if (i) std::cout << ",";
                std::cout << "[" << p << ",";
                PrintNum(ce.cwnd);
                std::cout << ",";
                PrintNum(ce.rate_b_ms);
                std::cout << "," << static_cast<int>(ce.bbr_mode)
                          << "," << (ce.l4s_fallback ? 1 : 0)
                          << "," << ((now_ms < ce.policer_until_ms) ? 1 : 0)
                          << "," << ((now_ms < ce.bbr_ny_hold_until_ms) ? 1 : 0)
                          << "," << (std::isfinite(ce.media_cwnd_cap) ? 1 : 0)
                          << "," << ctrl->NCoupled(p, now_ms) << "]";
            }
            std::cout << "],\"mods\":[";
            for (size_t i = 0; i < ws_vec.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "[" << ws_vec[i].first << ",";
                PrintNum(ctrl->GetPacingModFactor(ws_vec[i].first, now_ms));
                std::cout << "]";
            }
            std::cout << "],\"probes\":[";
            for (size_t i = 0; i < last_probes.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "[" << last_probes[i].path_id << "," << (last_probes[i].packet_pair ? 1 : 0)
                          << "," << last_probes[i].pair_size << "]";
            }
            std::cout << "],\"sbl_edges\":[";
            std::vector<ScionEdge> sbls;
            for (const auto& kv : ctrl->graph.sbl_edges) {
                if (now_ms < kv.second) sbls.push_back(kv.first);
            }
            std::sort(sbls.begin(), sbls.end());
            for (size_t i = 0; i < sbls.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "[" << sbls[i].as_u << "," << sbls[i].if_u << "," << sbls[i].as_v << "," << sbls[i].if_v << "]";
            }
            std::cout << "],\"sbd_confirmed\":" << ctrl->graph.lockin_confirmed_pairs
                      << ",\"sbd_epochs\":" << ctrl->graph.lockin_epochs_run
                      << ",\"cbr_scale\":";
            PrintNum(cbr_scale);
            std::cout << ",\"ret_path\":" << ret_path
                      << ",\"last_silence\":" << last_silence << "}\n";
        }
    }
    return 0;
}
