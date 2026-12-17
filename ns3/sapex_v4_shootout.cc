// SAPEX-NG v3.2 Tier-2 High-Fidelity Multi-Hop Opaque Intra-AS ns-3.49 Shootout
//
// Evaluates P1+ (MP-BBRv3-Q+), P2+ (MP-Copa-SF+), SAPEX-v3 External-OLIA Adapter,
// SAPEX-NG v2.1, MPQUIC-OLIA, Draft-Exact BBRv3, SP-Copa, and native ns-3 TcpCubic/TcpBbr
// across ALL 10 Gold-Matrix Tier-2 scenarios (T2-1 .. T2-10).
//
// Zero-Oracle Guarantee:
//   - Every SCION AS hides 2-4 real internal ns-3 router nodes & mixed queues.
//   - Controller sees ONLY inter-AS border edges (as_u, if_u, as_v, if_v).
//   - Real IPv4 ECN (Socket::SetIpTos / SocketIpTosTag), real W_rx reorder buffer & HoL stalls,
//     real causal 3-dup-ACK & RFC 9002 PTO timers, real ns3::WifiHelper 802.11ax MAC/PHY,
//     real ns3::TcpCubic & ns3::TcpBbr competitors sharing the exact physical QueueDisc!

#include "sapex_v4_core.h"

#include "ns3/applications-module.h"
#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/mobility-module.h"
#include "ns3/network-module.h"
#include "ns3/point-to-point-module.h"
#include "ns3/traffic-control-module.h"
#include "ns3/wifi-module.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <numeric>
#include <random>
#include <set>
#include <sstream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

using namespace ns3;
using namespace sapex_v4;

// ---------------------------------------------------------------------------
// 1. Custom 60-Byte Wire Header (Real Serialized UDP Payload; 1400B App + 60B + 28B = 1488B <= 1500B MTU)
// ---------------------------------------------------------------------------

enum SapexPktFlags : uint16_t {
    FLAG_DATA = 1u << 0,
    FLAG_ACK = 1u << 1,
    FLAG_PROBE = 1u << 2,
    FLAG_PAIR1 = 1u << 3,
    FLAG_PAIR2 = 1u << 4,
    FLAG_FWD_TSN = 1u << 5,
    FLAG_SCMP_SPOOF = 1u << 6,
    FLAG_PAIR_PAD = 1u << 7
};

class SapexPacketHeader : public Header {
  public:
    uint32_t flow_id = 0;
    int16_t path_id = 0;
    int16_t reply_path_id = 0;
    uint16_t flags = 0;
    uint16_t extra_field = 0;    // low 15 bits: deadline_rel_ms; bit 15: ecn_echo
    uint64_t seq_num = 0;
    uint32_t path_seq = 0;
    uint32_t ack_rwnd_free = 0;
    uint64_t tx_ns = 0;
    uint64_t rx_ns = 0;          // ACK: rx_clock_ns; DATA: piggybacked cum_fwd_tsn
    uint32_t pair_disp_ns = 0;
    uint32_t ack_cum_pseq = 0;   // ACK: cumulative per-path pseq
    uint64_t ack_sack_mask = 0;  // ACK: 64-bit SACK bitmap; DATA: frame create_ns (eval metric only)

    static TypeId GetTypeId() {
        static TypeId tid = TypeId("ns3::SapexPacketHeader")
                                .SetParent<Header>()
                                .AddConstructor<SapexPacketHeader>();
        return tid;
    }
    TypeId GetInstanceTypeId() const override { return GetTypeId(); }
    uint32_t GetSerializedSize() const override { return 60; }
    void Print(std::ostream& os) const override {
        os << "flow=" << flow_id << " path=" << path_id << " seq=" << seq_num << " pseq=" << path_seq;
    }
    void Serialize(Buffer::Iterator i) const override {
        i.WriteHtonU32(flow_id);
        i.WriteHtonU16(static_cast<uint16_t>(path_id));
        i.WriteHtonU16(static_cast<uint16_t>(reply_path_id));
        i.WriteHtonU16(flags);
        i.WriteHtonU16(extra_field);
        i.WriteHtonU64(seq_num);
        i.WriteHtonU32(path_seq);
        i.WriteHtonU32(ack_rwnd_free);
        i.WriteHtonU64(tx_ns);
        i.WriteHtonU64(rx_ns);
        i.WriteHtonU32(pair_disp_ns);
        i.WriteHtonU32(ack_cum_pseq);
        i.WriteHtonU64(ack_sack_mask);
    }
    uint32_t Deserialize(Buffer::Iterator i) override {
        flow_id = i.ReadNtohU32();
        path_id = static_cast<int16_t>(i.ReadNtohU16());
        reply_path_id = static_cast<int16_t>(i.ReadNtohU16());
        flags = i.ReadNtohU16();
        extra_field = i.ReadNtohU16();
        seq_num = i.ReadNtohU64();
        path_seq = i.ReadNtohU32();
        ack_rwnd_free = i.ReadNtohU32();
        tx_ns = i.ReadNtohU64();
        rx_ns = i.ReadNtohU64();
        pair_disp_ns = i.ReadNtohU32();
        ack_cum_pseq = i.ReadNtohU32();
        ack_sack_mask = i.ReadNtohU64();
        return GetSerializedSize();
    }

    bool GetEcnEcho() const noexcept { return (extra_field & (1u << 15)) != 0; }
    void SetEcnEcho(bool v) noexcept {
        if (v) extra_field |= (1u << 15);
        else extra_field &= static_cast<uint16_t>(~(1u << 15));
    }
    uint32_t GetDeadlineRelMs() const noexcept { return extra_field & 0x7FFFu; }
    void SetDeadlineRelMs(uint32_t d) noexcept {
        extra_field = static_cast<uint16_t>((extra_field & 0x8000u) | (std::min<uint32_t>(d, 0x7FFFu) & 0x7FFFu));
    }
};

// Deterministic per-seed PRNG for genuine start-time/phase/event randomization (zero pseudoreplication!)
inline double SeedUniform(std::mt19937& rng, double lo, double hi) {
    std::uniform_real_distribution<double> d(lo, hi);
    return d(rng);
}

// ---------------------------------------------------------------------------
// 2. Helper Utilities: Percentile, QueueDisc Factory, Multi-Hop SCION Topology
// ---------------------------------------------------------------------------

inline double Percentile(std::vector<double> v, double p) {
    if (v.empty()) return 0.0;
    std::sort(v.begin(), v.end());
    double idx = (p / 100.0) * static_cast<double>(v.size() - 1);
    size_t lo = static_cast<size_t>(std::floor(idx));
    size_t hi = std::min(v.size() - 1, lo + 1);
    double frac = idx - lo;
    return v[lo] * (1.0 - frac) + v[hi] * frac;
}

struct LinkHandle {
    Ptr<Node> u;
    Ptr<Node> v;
    Ptr<PointToPointNetDevice> dev_u;
    Ptr<PointToPointNetDevice> dev_v;
    Ptr<PointToPointChannel> chan;
    Ipv4Address ip_u;
    Ipv4Address ip_v;
    uint32_t if_u = 0;
    uint32_t if_v = 0;
    Ptr<QueueDisc> qdisc_u;
    Ptr<QueueDisc> qdisc_v;
};

struct WifiLinkHandle {
    Ptr<Node> sta;
    Ptr<Node> ap;
    Ipv4Address ip_sta;
    Ipv4Address ip_ap;
    uint32_t if_sta = 0;
    uint32_t if_ap = 0;
};

class MultiHopScionNetwork {
  public:
    InternetStackHelper internet;
    Ipv4StaticRoutingHelper static_routing;
    uint32_t next_link_subnet = 1;  // 10.<a>.<b>.0/30
    std::vector<Ptr<Node>> all_nodes;
    std::vector<LinkHandle> links;

    Ptr<Node> CreateNode() {
        Ptr<Node> n = CreateObject<Node>();
        internet.Install(n);
        all_nodes.push_back(n);
        return n;
    }

    static Ptr<QueueDisc> InstallQdisc(Ptr<NetDevice> dev, const std::string& qkind, uint32_t q_pkts, double rate_mbps) {
        TrafficControlHelper tch;
        std::string max_s = std::to_string(std::max<uint32_t>(2, q_pkts)) + "p";
        if (qkind == "codel_ecn") {
            tch.SetRootQueueDisc("ns3::CoDelQueueDisc",
                                 "UseEcn", BooleanValue(true),
                                 "Target", StringValue("5ms"),
                                 "Interval", StringValue("100ms"),
                                 "MaxSize", StringValue(max_s));
        } else if (qkind == "l4s_codel") {
            tch.SetRootQueueDisc("ns3::CoDelQueueDisc",
                                 "UseEcn", BooleanValue(true),
                                 "UseL4s", BooleanValue(true),
                                 "CeThreshold", StringValue("1ms"),
                                 "Target", StringValue("5ms"),
                                 "Interval", StringValue("100ms"),
                                 "MaxSize", StringValue(max_s));
        } else if (qkind == "fq_codel") {
            tch.SetRootQueueDisc("ns3::FqCoDelQueueDisc",
                                 "UseEcn", BooleanValue(true),
                                 "Target", StringValue("5ms"),
                                 "Interval", StringValue("100ms"),
                                 "MaxSize", StringValue(max_s));
        } else if (qkind == "pie_ecn") {
            tch.SetRootQueueDisc("ns3::PieQueueDisc",
                                 "UseEcn", BooleanValue(true),
                                 "QueueDelayReference", TimeValue(MilliSeconds(15)),
                                 "MaxSize", StringValue(max_s));
        } else if (qkind == "tbf_policer") {
            // Zero-queue ISP Token-Bucket Policer (Rate = rate_mbps, tiny 12 KB burst, 2p queue!)
            std::ostringstream rs;
            rs << std::fixed << std::setprecision(2) << rate_mbps << "Mbps";
            tch.SetRootQueueDisc("ns3::TbfQueueDisc",
                                 "Rate", DataRateValue(DataRate(rs.str())),
                                 "PeakRate", DataRateValue(DataRate("0bps")),
                                 "Burst", UintegerValue(12000),
                                 "Mtu", UintegerValue(1500),
                                 "MaxSize", StringValue("2p"));
        } else {
            // Default: drop-tail FIFO QueueDisc (exact packet limit!)
            tch.SetRootQueueDisc("ns3::FifoQueueDisc", "MaxSize", StringValue(max_s));
        }
        QueueDiscContainer qdc = tch.Install(dev);
        return qdc.Get(0);
    }

    LinkHandle AddLink(Ptr<Node> u,
                       Ptr<Node> v,
                       double rate_mbps,
                       double delay_ms,
                       const std::string& fwd_qkind = "fifo",
                       uint32_t fwd_q_pkts = 1000,
                       double fwd_err_rate = 0.0,
                       bool burst_err = false,
                       const std::string& rev_qkind = "fifo",
                       uint32_t rev_q_pkts = 1000,
                       double rev_err_rate = 0.0,
                       double policer_rate_mbps = 0.0) {
        PointToPointHelper p2p;
        std::ostringstream rs, ds;
        rs << std::fixed << std::setprecision(3) << rate_mbps << "Mbps";
        ds << std::fixed << std::setprecision(3) << delay_ms << "ms";
        p2p.SetDeviceAttribute("DataRate", StringValue(rs.str()));
        p2p.SetChannelAttribute("Delay", StringValue(ds.str()));
        // Critical ns-3 best practice: 1-packet NIC ring so 100% of queuing & ECN happens in QueueDisc!
        p2p.SetQueue("ns3::DropTailQueue", "MaxSize", StringValue("1p"));

        NetDeviceContainer devs = p2p.Install(u, v);
        Ptr<PointToPointNetDevice> du = DynamicCast<PointToPointNetDevice>(devs.Get(0));
        Ptr<PointToPointNetDevice> dv = DynamicCast<PointToPointNetDevice>(devs.Get(1));
        Ptr<PointToPointChannel> ch = DynamicCast<PointToPointChannel>(du->GetChannel());

        double q_rate = (policer_rate_mbps > 0.0) ? policer_rate_mbps : rate_mbps;
        Ptr<QueueDisc> qu = InstallQdisc(du, fwd_qkind, fwd_q_pkts, q_rate);
        Ptr<QueueDisc> qv = InstallQdisc(dv, rev_qkind, rev_q_pkts, rate_mbps);

        if (fwd_err_rate > 0.0) {
            if (burst_err) {
                Ptr<BurstErrorModel> em = CreateObject<BurstErrorModel>();
                em->SetAttribute("ErrorRate", DoubleValue(fwd_err_rate));
                em->SetAttribute("BurstSize", StringValue("ns3::UniformRandomVariable[Min=2|Max=5]"));
                dv->SetReceiveErrorModel(em);
            } else {
                Ptr<RateErrorModel> em = CreateObject<RateErrorModel>();
                em->SetAttribute("ErrorUnit", EnumValue(RateErrorModel::ERROR_UNIT_PACKET));
                em->SetAttribute("ErrorRate", DoubleValue(fwd_err_rate));
                dv->SetReceiveErrorModel(em);
            }
        }
        if (rev_err_rate > 0.0) {
            Ptr<RateErrorModel> em = CreateObject<RateErrorModel>();
            em->SetAttribute("ErrorUnit", EnumValue(RateErrorModel::ERROR_UNIT_PACKET));
            em->SetAttribute("ErrorRate", DoubleValue(rev_err_rate));
            du->SetReceiveErrorModel(em);
        }

        uint32_t s_idx = next_link_subnet++;
        uint32_t oct2 = (s_idx / 64) + 1;
        uint32_t oct3 = (s_idx % 64) * 4;
        std::ostringstream base;
        base << "10." << oct2 << "." << oct3 << ".0";
        Ipv4AddressHelper addr;
        addr.SetBase(base.str().c_str(), "255.255.255.252");
        Ipv4InterfaceContainer ifc = addr.Assign(devs);

        LinkHandle lh;
        lh.u = u;
        lh.v = v;
        lh.dev_u = du;
        lh.dev_v = dv;
        lh.chan = ch;
        lh.ip_u = ifc.GetAddress(0);
        lh.ip_v = ifc.GetAddress(1);
        lh.if_u = u->GetObject<Ipv4>()->GetInterfaceForDevice(du);
        lh.if_v = v->GetObject<Ipv4>()->GetInterfaceForDevice(dv);
        lh.qdisc_u = qu;
        lh.qdisc_v = qv;
        links.push_back(lh);
        return lh;
    }

    // Assigns a GLOBAL-scoped /32 alias on the node's first non-loopback interface (ifIndex 1)
    static Ipv4Address AddLoopbackAlias(Ptr<Node> node, const std::string& ip_str) {
        Ptr<Ipv4> ipv4 = node->GetObject<Ipv4>();
        uint32_t if_idx = (ipv4->GetNInterfaces() > 1) ? 1u : 0u;
        Ipv4Address ip(ip_str.c_str());
        Ipv4InterfaceAddress ifa(ip, Ipv4Mask("255.255.255.255"));
        ifa.SetScope(Ipv4InterfaceAddress::GLOBAL);
        ipv4->AddAddress(if_idx, ifa);
        return ip;
    }

    // Installs exact static /32 route along a node/link chain (u -> ... -> v)
    void InstallChainRoute(const std::vector<Ptr<Node>>& nodes,
                           const std::vector<LinkHandle>& chain,
                           Ipv4Address dst_ip) {
        for (size_t i = 0; i < chain.size(); ++i) {
            Ptr<Node> cur = nodes[i];
            Ptr<Node> nxt = nodes[i + 1];
            const auto& lh = chain[i];
            Ptr<Ipv4StaticRouting> sr = static_routing.GetStaticRouting(cur->GetObject<Ipv4>());
            if (lh.u == cur && lh.v == nxt) {
                sr->AddHostRouteTo(dst_ip, lh.ip_v, lh.if_u);
            } else {
                sr->AddHostRouteTo(dst_ip, lh.ip_u, lh.if_v);
            }
        }
    }

    struct PathEndpoints {
        Ipv4Address dst_ip;
        Ipv4Address src_ip;
    };

    PathEndpoints RegisterScionPath(Ptr<Node> src_node,
                                    Ptr<Node> dst_node,
                                    int pid,
                                    const std::vector<Ptr<Node>>& hop_nodes,
                                    const std::vector<LinkHandle>& hop_links) {
        std::ostringstream d_ss, s_ss;
        d_ss << "10.200." << (pid / 250) << "." << ((pid % 250) + 1);
        s_ss << "10.210." << (pid / 250) << "." << ((pid % 250) + 1);
        Ipv4Address dip = AddLoopbackAlias(dst_node, d_ss.str());
        Ipv4Address sip = AddLoopbackAlias(src_node, s_ss.str());
        InstallChainRoute(hop_nodes, hop_links, dip);
        std::vector<Ptr<Node>> rev_nodes(hop_nodes.rbegin(), hop_nodes.rend());
        std::vector<LinkHandle> rev_links(hop_links.rbegin(), hop_links.rend());
        InstallChainRoute(rev_nodes, rev_links, sip);
        return {dip, sip};
    }

    // Real IEEE 802.11ax Wi-Fi link (STA <-> AP) with optional contending STA!
    WifiLinkHandle AddWifi80211axLink(Ptr<Node> sta, Ptr<Node> ap, Ptr<Node> contender_sta = nullptr) {
        WifiHelper wifi;
        wifi.SetStandard(WIFI_STANDARD_80211ax);
        wifi.SetRemoteStationManager("ns3::ConstantRateWifiManager",
                                     "DataMode", StringValue("HeMcs5"),
                                     "ControlMode", StringValue("OfdmRate24Mbps"));
        wifi.ConfigHeOptions("GuardInterval", TimeValue(NanoSeconds(800)));

        auto channel = YansWifiChannelHelper::Default();
        YansWifiPhyHelper phy;
        phy.SetChannel(channel.Create());
        phy.Set("ChannelSettings", StringValue("{0, 40, BAND_5GHZ, 0}"));

        WifiMacHelper mac;
        Ssid ssid("scion-wifi-ax");
        mac.SetType("ns3::StaWifiMac", "Ssid", SsidValue(ssid), "MpduBufferSize", UintegerValue(64));
        NodeContainer stas;
        stas.Add(sta);
        if (contender_sta) stas.Add(contender_sta);
        NetDeviceContainer sta_devs = wifi.Install(phy, mac, stas);

        mac.SetType("ns3::ApWifiMac", "EnableBeaconJitter", BooleanValue(false), "Ssid", SsidValue(ssid));
        NetDeviceContainer ap_dev = wifi.Install(phy, mac, ap);

        MobilityHelper mob;
        Ptr<ListPositionAllocator> pos = CreateObject<ListPositionAllocator>();
        pos->Add(Vector(0.0, 0.0, 0.0));   // AP
        pos->Add(Vector(5.0, 0.0, 0.0));   // STA
        if (contender_sta) pos->Add(Vector(6.0, 2.0, 0.0));
        mob.SetPositionAllocator(pos);
        mob.SetMobilityModel("ns3::ConstantPositionMobilityModel");
        mob.Install(ap);
        mob.Install(stas);

        Ipv4AddressHelper addr;
        addr.SetBase("10.180.1.0", "255.255.255.0");
        NetDeviceContainer all_w;
        all_w.Add(ap_dev.Get(0));
        for (uint32_t i = 0; i < sta_devs.GetN(); ++i) all_w.Add(sta_devs.Get(i));
        Ipv4InterfaceContainer ifc = addr.Assign(all_w);

        WifiLinkHandle wh;
        wh.ap = ap;
        wh.sta = sta;
        wh.ip_ap = ifc.GetAddress(0);
        wh.ip_sta = ifc.GetAddress(1);
        wh.if_ap = ap->GetObject<Ipv4>()->GetInterfaceForDevice(ap_dev.Get(0));
        wh.if_sta = sta->GetObject<Ipv4>()->GetInterfaceForDevice(sta_devs.Get(0));
        return wh;
    }

    // Native ns-3 TcpCubic / TcpBbr Bulk flow (used BOTH as competitor AND as ground-truth SP baseline!)
    struct TcpFlowHandle {
        Ptr<PacketSink> sink;
        Ipv4Address dst_ip;
        uint64_t bytes_at_meas_start = 0;
        uint64_t bytes_at_meas_end = 0;
        bool has_meas_end = false;
        double meas_start_s = 0.0;
        double stop_s = 0.0;
        double GetGoodputMbps() const {
            if (!sink || stop_s <= meas_start_s) return 0.0;
            uint64_t tot = has_meas_end ? bytes_at_meas_end : sink->GetTotalRx();
            uint64_t delta = (tot >= bytes_at_meas_start) ? (tot - bytes_at_meas_start) : 0;
            return (static_cast<double>(delta) * 8.0) / ((stop_s - meas_start_s) * 1e6);
        }
    };

    std::shared_ptr<TcpFlowHandle> AddTcpFlow(Ptr<Node> src,
                                              Ptr<Node> dst,
                                              const std::vector<Ptr<Node>>& hop_nodes,
                                              const std::vector<LinkHandle>& hop_links,
                                              const std::string& tcp_kind,  // "TcpCubic" or "TcpBbr"
                                              uint16_t port,
                                              double start_s,
                                              double stop_s,
                                              double meas_start_s,
                                              bool use_ecn,
                                              uint32_t rwnd_bytes = 0) {
        TypeId tid = (tcp_kind == "TcpBbr") ? TcpBbr::GetTypeId() : TcpCubic::GetTypeId();
        src->GetObject<TcpL4Protocol>()->SetAttribute("SocketType", TypeIdValue(tid));
        dst->GetObject<TcpL4Protocol>()->SetAttribute("SocketType", TypeIdValue(tid));
        Config::SetDefault("ns3::TcpSocketBase::UseEcn", StringValue(use_ecn ? "On" : "Off"));
        if (rwnd_bytes > 0) {
            Config::SetDefault("ns3::TcpSocket::RcvBufSize", UintegerValue(rwnd_bytes));
            Config::SetDefault("ns3::TcpSocket::SndBufSize", UintegerValue(rwnd_bytes));
        } else {
            // 6 MiB (= 1.5 BDP at 1 Gbps / 32ms RTT, 12x BDP on 802.11ax):
            // full 1 Gbps throughput WITHOUT triggering ns-3's O(N^2) TcpTxBuffer SACK scan under 1% loss!
            Config::SetDefault("ns3::TcpSocket::RcvBufSize", UintegerValue(6291456));
            Config::SetDefault("ns3::TcpSocket::SndBufSize", UintegerValue(6291456));
        }

        Ipv4Address dip = (hop_links.back().v == dst) ? hop_links.back().ip_v : hop_links.back().ip_u;
        Ipv4Address sip = (hop_links.front().u == src) ? hop_links.front().ip_u : hop_links.front().ip_v;
        InstallChainRoute(hop_nodes, hop_links, dip);
        std::vector<Ptr<Node>> rn(hop_nodes.rbegin(), hop_nodes.rend());
        std::vector<LinkHandle> rl(hop_links.rbegin(), hop_links.rend());
        InstallChainRoute(rn, rl, sip);

        PacketSinkHelper sink_h("ns3::TcpSocketFactory", InetSocketAddress(Ipv4Address::GetAny(), port));
        ApplicationContainer sink_app = sink_h.Install(dst);
        sink_app.Start(Seconds(0.0));
        sink_app.Stop(Seconds(stop_s + 0.5));

        BulkSendHelper bulk_h("ns3::TcpSocketFactory", InetSocketAddress(dip, port));
        bulk_h.SetAttribute("MaxBytes", UintegerValue(0));
        ApplicationContainer src_app = bulk_h.Install(src);
        src_app.Start(Seconds(start_s));
        src_app.Stop(Seconds(stop_s));

        auto handle = std::make_shared<TcpFlowHandle>();
        handle->sink = DynamicCast<PacketSink>(sink_app.Get(0));
        handle->dst_ip = dip;
        handle->meas_start_s = meas_start_s;
        handle->stop_s = stop_s;
        if (meas_start_s > 0.0) {
            Simulator::Schedule(Seconds(meas_start_s), [handle]() {
                if (handle->sink) handle->bytes_at_meas_start = handle->sink->GetTotalRx();
            });
        }
        Simulator::Schedule(Seconds(stop_s), [handle]() {
            if (handle->sink) {
                handle->bytes_at_meas_end = handle->sink->GetTotalRx();
                handle->has_meas_end = true;
            }
        });
        return handle;
    }

    void AddUdpCrossTraffic(Ptr<Node> src,
                            Ptr<Node> dst,
                            const std::vector<Ptr<Node>>& hop_nodes,
                            const std::vector<LinkHandle>& hop_links,
                            uint16_t port,
                            double rate_mbps,
                            double on_s,
                            double off_s,
                            double start_s,
                            double stop_s,
                            bool stochastic = false) {
        uint32_t tag = next_link_subnet++;
        std::ostringstream d_ss;
        d_ss << "10.240." << (tag / 250) << "." << ((tag % 250) + 1);
        Ipv4Address dip = AddLoopbackAlias(dst, d_ss.str());
        InstallChainRoute(hop_nodes, hop_links, dip);

        PacketSinkHelper sh("ns3::UdpSocketFactory", InetSocketAddress(Ipv4Address::GetAny(), port));
        ApplicationContainer sa = sh.Install(dst);
        sa.Start(Seconds(0.0));
        sa.Stop(Seconds(stop_s + 0.5));

        OnOffHelper ooh("ns3::UdpSocketFactory", InetSocketAddress(dip, port));
        std::ostringstream rs, ons, offs;
        rs << std::fixed << std::setprecision(2) << rate_mbps << "Mbps";
        if (stochastic) {
            ons << "ns3::ExponentialRandomVariable[Mean=" << on_s << "]";
            offs << "ns3::ExponentialRandomVariable[Mean=" << off_s << "]";
        } else {
            ons << "ns3::ConstantRandomVariable[Constant=" << on_s << "]";
            offs << "ns3::ConstantRandomVariable[Constant=" << off_s << "]";
        }
        ooh.SetAttribute("DataRate", StringValue(rs.str()));
        ooh.SetAttribute("PacketSize", UintegerValue(1200));
        ooh.SetAttribute("OnTime", StringValue(ons.str()));
        ooh.SetAttribute("OffTime", StringValue(offs.str()));
        ApplicationContainer ca = ooh.Install(src);
        ca.Start(Seconds(start_s));
        ca.Stop(Seconds(stop_s));
    }
};

// ---------------------------------------------------------------------------
// 3. Real Causal Packet-Level SAPEX UDP Multipath Transport (Sender & Receiver)
// ---------------------------------------------------------------------------

struct TransportStats {
    uint64_t unique_bytes_rx = 0;
    uint64_t unique_bytes_meas = 0;
    uint64_t data_bytes_tx = 0;
    uint64_t shadow_bytes_tx = 0;
    uint64_t pkts_sent = 0;
    uint64_t pkts_acked = 0;
    uint64_t pkts_lost = 0;
    uint64_t rx_rwnd_drops = 0;
    uint64_t frames_created = 0;
    uint64_t frames_on_time = 0;
    uint64_t frames_missed = 0;
    uint64_t cbr_reordered = 0;
    uint64_t cbr_delivered = 0;
    uint64_t cbr_max_reorder_depth = 0;
    double hol_stall_ms = 0.0;        // Real W_rx receive-window blocking duration (ms)
    std::vector<double> reassembly_delays_ms;  // Per-packet OOO reassembly wait (ms)
    std::vector<double> pkt_delays_ms;
    std::vector<double> rpc_fcts_ms;
    std::vector<double> tick_us;
    std::vector<double> ack_ns;
    std::unordered_map<int, uint64_t> bytes_by_path;
    std::unordered_map<int, uint64_t> bytes_by_path_meas;
    double first_failover_ms = -1.0;
    uint64_t expiry_drops = 0;
};

class SapexReceiverApp : public Application {
  public:
    uint16_t rx_port = 9000;
    uint16_t ack_port = 9100;
    uint32_t rwnd_pkts = 0;  // 0 = unbounded
    bool allow_rx_ts = true;
    bool allow_ecn = true;
    bool allow_peer_coop = true;
    bool is_cbr = false;
    bool is_media = false;
    double meas_start_ms = 0.0;
    double meas_end_ms = 1e18;
    std::unordered_map<int, Ipv4Address> rev_path_ips;
    std::shared_ptr<TransportStats> stats;

    // Receiver state
    Ptr<Socket> rx_sock;
    Ptr<Socket> tx_sock;
    uint64_t rcv_nxt = 1;
    struct OooEntry {
        uint32_t bytes = 0;
        double arrival_ms = 0.0;
        int path_id = 0;
    };
    std::map<uint64_t, OooEntry> ooo_buf;
    std::unordered_set<uint64_t> seen_seqs;
    bool in_hol_stall = false;
    double hol_start_ms = 0.0;
    uint64_t cbr_max_seq_seen = 0;
    // Arbitrary large non-zero receiver clock offset (+1.5e8 ms = +1.5e14 ns > 1e8 ms)
    // to continuously prove clock-offset invariance in every single run!
    uint64_t rx_clock_offset_ns = 150000000000000ULL;
    struct Pair1Info {
        uint32_t probe_id = 0;
        uint64_t first_ns = 0;
        uint64_t last_ns = 0;
        std::vector<double> gaps;
    };
    std::unordered_map<int, Pair1Info> pair1_rx;  // path_id -> Pathrate 4-packet train tracker
    struct PerPathAckTracker {
        uint32_t largest_rx_pseq = 0;
        uint64_t rx_mask = 0;  // RFC 9000 backward ACK bitmap: bit k (0..63) == 1 iff (largest_rx_pseq - 1 - k) received
    };
    std::unordered_map<int, PerPathAckTracker> path_ack_track;

    void FlushHol(double now_ms) {
        if (in_hol_stall && stats) {
            stats->hol_stall_ms += std::max(0.0, now_ms - hol_start_ms);
            in_hol_stall = false;
        }
    }

    void StartApplication() override {
        rx_sock = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        rx_sock->SetIpRecvTos(true);  // Real IPv4 ECN CE detection!
        rx_sock->Bind(InetSocketAddress(Ipv4Address::GetAny(), rx_port));
        rx_sock->SetRecvCallback(MakeCallback(&SapexReceiverApp::HandleRead, this));

        tx_sock = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        tx_sock->Bind();
    }

    void StopApplication() override {
        FlushHol(Simulator::Now().GetSeconds() * 1000.0);
        if (rx_sock) rx_sock->Close();
        if (tx_sock) tx_sock->Close();
    }

    void DeliverInOrder(uint32_t bytes, int path_id, double arr_ms, double now_ms) {
        if (!stats) return;
        stats->unique_bytes_rx += bytes;
        stats->bytes_by_path[path_id] += bytes;
        if (now_ms >= meas_start_ms && now_ms <= meas_end_ms) {
            stats->unique_bytes_meas += bytes;
            stats->bytes_by_path_meas[path_id] += bytes;
        }
        if (stats->reassembly_delays_ms.size() < 200000) {
            stats->reassembly_delays_ms.push_back(std::max(0.0, now_ms - arr_ms));
        }
    }

    void AdvanceFwdTsn(uint64_t skip_up_to, double now_ms) {
        if (skip_up_to >= rcv_nxt) {
            rcv_nxt = skip_up_to + 1;
            while (!ooo_buf.empty() && ooo_buf.begin()->first < rcv_nxt) {
                ooo_buf.erase(ooo_buf.begin());
            }
            while (!ooo_buf.empty() && ooo_buf.begin()->first == rcv_nxt) {
                auto e = ooo_buf.begin()->second;
                ooo_buf.erase(ooo_buf.begin());
                if (!is_media) DeliverInOrder(e.bytes, e.path_id, e.arrival_ms, now_ms);
                ++rcv_nxt;
            }
            UpdateHolState(now_ms);
        }
    }

    void HandleRead(Ptr<Socket> sock) {
        Ptr<Packet> pkt;
        Address from;
        while ((pkt = sock->RecvFrom(from))) {
            uint64_t now_ns = Simulator::Now().GetNanoSeconds();
            double now_ms = static_cast<double>(now_ns) / 1e6;

            bool ecn_ce = false;
            SocketIpTosTag tos_tag;
            if (pkt->PeekPacketTag(tos_tag)) {
                ecn_ce = ((tos_tag.GetTos() & 0x03u) == 0x03u);
            }

            SapexPacketHeader hdr;
            if (pkt->GetSize() < hdr.GetSerializedSize()) continue;
            pkt->RemoveHeader(hdr);
            // Strict honest app-payload goodput: NEVER count transport header bytes!
            uint32_t payload_bytes = pkt->GetSize();

            // Causal 1-RTT FORWARD-TSN for C2 Real-Time Media (both standalone AND piggybacked!)
            if (hdr.flags & FLAG_FWD_TSN) {
                AdvanceFwdTsn(hdr.seq_num, now_ms);
                continue;
            }
            if ((hdr.flags & FLAG_DATA) && hdr.rx_ns > 0) {
                AdvanceFwdTsn(hdr.rx_ns, now_ms);
            }

            // Symmetric 4-packet Pathrate dispersion train (max(mean_gap, median_gap) across 3 gaps, matching Go!)
            uint32_t disp_ns = 0;
            if (hdr.flags & FLAG_PAIR1) {
                pair1_rx[hdr.path_id] = {hdr.path_seq, now_ns, now_ns, {}};
                continue;  // Echo dispersion on PAIR2!
            }
            if (hdr.flags & FLAG_PAIR_PAD) {
                auto it = pair1_rx.find(hdr.path_id);
                if (it != pair1_rx.end() && hdr.path_seq == it->second.probe_id && now_ns > it->second.last_ns) {
                    it->second.gaps.push_back(static_cast<double>(now_ns - it->second.last_ns));
                    it->second.last_ns = now_ns;
                }
                continue;
            }
            if (hdr.flags & FLAG_PAIR2) {
                auto it = pair1_rx.find(hdr.path_id);
                if (it != pair1_rx.end()) {
                    if (hdr.path_seq == it->second.probe_id && now_ns > it->second.first_ns) {
                        if (now_ns > it->second.last_ns) {
                            it->second.gaps.push_back(static_cast<double>(now_ns - it->second.last_ns));
                        }
                        size_t n_gaps = std::max<size_t>(1, it->second.gaps.size());
                        double eff = static_cast<double>(now_ns - it->second.first_ns) / static_cast<double>(n_gaps);
                        if (it->second.gaps.size() >= 3) {
                            std::sort(it->second.gaps.begin(), it->second.gaps.end());
                            eff = std::max(eff, it->second.gaps[it->second.gaps.size() / 2]);
                        } else if (it->second.gaps.size() == 2) {
                            eff = std::max(eff, 0.75 * std::max(it->second.gaps[0], it->second.gaps[1]));
                        }
                        disp_ns = static_cast<uint32_t>(std::min<double>(eff, 4.29e9));
                    }
                    pair1_rx.erase(it);
                }
            }

            bool is_data = (hdr.flags & FLAG_DATA) != 0;
            if (is_data && stats) {
                // True end-to-end packet latency (includes holdback for CBR & sender queue+retx for C2 Media!)
                uint64_t origin_ns = (hdr.ack_sack_mask > 0 && hdr.ack_sack_mask <= now_ns) ? hdr.ack_sack_mask : hdr.tx_ns;
                double e2e_ms = (now_ns > origin_ns) ? (static_cast<double>(now_ns - origin_ns) / 1e6) : 0.0;
                double wire_owd_ms = (now_ns > hdr.tx_ns) ? (static_cast<double>(now_ns - hdr.tx_ns) / 1e6) : 0.0;
                if (is_cbr) {
                    if (seen_seqs.insert(hdr.seq_num).second) {
                        stats->unique_bytes_rx += payload_bytes;
                        bool in_meas = (now_ms >= meas_start_ms && now_ms <= meas_end_ms);
                        if (in_meas) {
                            stats->cbr_delivered += 1;
                            stats->unique_bytes_meas += payload_bytes;
                            stats->bytes_by_path_meas[hdr.path_id] += payload_bytes;
                            if (hdr.seq_num < cbr_max_seq_seen) {
                                stats->cbr_reordered += 1;
                                stats->cbr_max_reorder_depth = std::max(stats->cbr_max_reorder_depth, cbr_max_seq_seen - hdr.seq_num);
                            }
                        }
                        if (hdr.seq_num > cbr_max_seq_seen) cbr_max_seq_seen = hdr.seq_num;
                        stats->bytes_by_path[hdr.path_id] += payload_bytes;
                        if (stats->pkt_delays_ms.size() < 200000) stats->pkt_delays_ms.push_back(e2e_ms);
                    }
                } else if (is_media) {
                    // C2 Deadline-Partial Media: honest end-to-end age (now_ns - create_ns) <= deadline_ms!
                    bool is_first = seen_seqs.insert(hdr.seq_num).second;
                    if (is_first) {
                        stats->unique_bytes_rx += payload_bytes;
                        stats->bytes_by_path[hdr.path_id] += payload_bytes;
                        if (now_ms >= meas_start_ms && now_ms <= meas_end_ms) {
                            stats->unique_bytes_meas += payload_bytes;
                            stats->bytes_by_path_meas[hdr.path_id] += payload_bytes;
                        }
                        if (stats->pkt_delays_ms.size() < 200000) stats->pkt_delays_ms.push_back(e2e_ms);
                        uint32_t dl = hdr.GetDeadlineRelMs();
                        if (dl > 0 && e2e_ms <= static_cast<double>(dl)) stats->frames_on_time += 1;
                        else stats->frames_missed += 1;
                    }
                } else {
                    // Reliable Ordered Stream with REAL W_rx reorder buffer & IN-ORDER delivery accounting!
                    if (rwnd_pkts > 0 && hdr.seq_num >= rcv_nxt + rwnd_pkts) {
                        stats->rx_rwnd_drops += 1;
                        continue;
                    }
                    bool is_first = seen_seqs.insert(hdr.seq_num).second;
                    if (is_first) {
                        if (stats->pkt_delays_ms.size() < 200000) stats->pkt_delays_ms.push_back(wire_owd_ms);
                        if (hdr.seq_num == rcv_nxt) {
                            DeliverInOrder(payload_bytes, hdr.path_id, now_ms, now_ms);
                            ++rcv_nxt;
                            while (!ooo_buf.empty() && ooo_buf.begin()->first == rcv_nxt) {
                                auto e = ooo_buf.begin()->second;
                                ooo_buf.erase(ooo_buf.begin());
                                DeliverInOrder(e.bytes, e.path_id, e.arrival_ms, now_ms);
                                ++rcv_nxt;
                            }
                        } else if (hdr.seq_num > rcv_nxt) {
                            ooo_buf[hdr.seq_num] = {payload_bytes, now_ms, hdr.path_id};
                        }
                        UpdateHolState(now_ms);
                    }
                }
            }

            // RFC 9000 O(1) Largest-Acknowledged + 64-bit Backward ACK Bitmap (immune to permanent holes & reverse ACK drops!)
            uint32_t cum_p = 0;
            uint64_t sack_m = 0;
            if (is_data && hdr.path_seq > 0) {
                auto& tr = path_ack_track[hdr.path_id];
                uint32_t p = hdr.path_seq;
                if (tr.largest_rx_pseq == 0) {
                    tr.largest_rx_pseq = p;
                    tr.rx_mask = 0ULL;
                } else if (p > tr.largest_rx_pseq) {
                    uint32_t shift = p - tr.largest_rx_pseq;
                    if (shift >= 65u) {
                        tr.rx_mask = 0ULL;
                    } else if (shift == 64u) {
                        tr.rx_mask = (1ULL << 63);
                    } else {
                        tr.rx_mask = (tr.rx_mask << shift) | (1ULL << (shift - 1u));
                    }
                    tr.largest_rx_pseq = p;
                } else if (p < tr.largest_rx_pseq) {
                    uint32_t diff = tr.largest_rx_pseq - p;
                    if (diff >= 1u && diff <= 64u) {
                        tr.rx_mask |= (1ULL << (diff - 1u));
                    }
                }
                cum_p = tr.largest_rx_pseq;
                sack_m = tr.rx_mask;
            }

            // Send causal ACK back over chosen reply_path_id (or symmetric forward path!)
            SapexPacketHeader ack;
            ack.flow_id = hdr.flow_id;
            ack.path_id = hdr.path_id;
            ack.reply_path_id = hdr.reply_path_id;
            ack.flags = static_cast<uint16_t>(FLAG_ACK | (hdr.flags & (FLAG_PROBE | FLAG_PAIR2)));
            ack.seq_num = hdr.seq_num;
            ack.path_seq = hdr.path_seq;
            ack.tx_ns = hdr.tx_ns;
            ack.rx_ns = allow_rx_ts ? (now_ns + rx_clock_offset_ns) : 0ULL;
            ack.pair_disp_ns = allow_peer_coop ? disp_ns : 0u;
            ack.ack_cum_pseq = cum_p;
            ack.ack_sack_mask = sack_m;
            ack.SetEcnEcho(allow_ecn && ecn_ce);
            if (rwnd_pkts > 0) {
                // True receive-window span (max_ooo - rcv_nxt + 1), matching real TCP/QUIC rwnd!
                uint64_t used = ooo_buf.empty() ? 0ULL : (ooo_buf.rbegin()->first - rcv_nxt + 1);
                ack.ack_rwnd_free = (used < rwnd_pkts) ? static_cast<uint32_t>(rwnd_pkts - used) : 0u;
            } else {
                ack.ack_rwnd_free = 100000u;
            }

            Ptr<Packet> ack_pkt = Create<Packet>(12);
            ack_pkt->AddHeader(ack);
            int rpid = (allow_peer_coop && rev_path_ips.count(hdr.reply_path_id)) ? hdr.reply_path_id : hdr.path_id;
            auto it_ip = rev_path_ips.find(rpid);
            if (it_ip != rev_path_ips.end()) {
                tx_sock->SendTo(ack_pkt, 0, InetSocketAddress(it_ip->second, ack_port));
            }
        }
    }

  private:
    void UpdateHolState(double now_ms) {
        // Real receive-window HoL blocking: true when OOO window span >= rwnd_pkts (or >= 64 pkts gap if rwnd==0)
        bool blocked = false;
        if (!ooo_buf.empty()) {
            uint64_t span = ooo_buf.rbegin()->first - rcv_nxt + 1;
            blocked = (rwnd_pkts > 0) ? (span >= rwnd_pkts) : (span >= 128);
        }
        if (blocked && !in_hol_stall) {
            in_hol_stall = true;
            hol_start_ms = now_ms;
        } else if (!blocked && in_hol_stall) {
            if (stats) stats->hol_stall_ms += std::max(0.0, now_ms - hol_start_ms);
            in_hol_stall = false;
        }
    }
};

class SapexSenderApp : public Application {
  public:
    uint32_t flow_id = 1;
    uint16_t dst_port = 9000;
    uint16_t ack_port = 9100;
    uint32_t pkt_bytes = 1400;
    uint32_t rwnd_pkts = 0;  // 0 = unbounded
    bool is_cbr = false;
    bool equalize_cbr = true;
    double cbr_rate_mbps = 28.0;
    bool is_media = false;
    double media_rate_mbps = 12.0;
    uint32_t media_deadline_ms = 60;
    bool is_interactive_rpc = false;
    uint32_t rpc_count = 100;
    uint32_t rpc_pkts_each = 23;  // ~32 KB RPC
    double tick_interval_ms = 200.0;
    double stop_send_s = 12.0;

    std::shared_ptr<SapexV4Controller> ctrl;
    std::unordered_map<int, Ipv4Address> fwd_path_ips;
    std::shared_ptr<TransportStats> stats;

    // Runtime state
    Ptr<Socket> tx_sock;
    Ptr<Socket> ack_sock;
    uint64_t next_seq = 1;
    uint64_t snd_una = 1;
    uint64_t app_avail_seqs = std::numeric_limits<uint64_t>::max();
    uint32_t rpcs_done = 0;
    uint64_t cur_rpc_end_seq = 0;
    double cur_rpc_start_ms = 0.0;
    uint64_t media_gen_seqs = 0;
    double media_last_gen_ms = 0.0;
    uint32_t peer_rwnd_free = 100000;

    struct InflightPkt {
        uint64_t seq = 0;
        uint32_t pseq = 0;
        int path_id = 0;
        double tx_ms = 0.0;
        double create_ms = 0.0;
        uint32_t bytes = 1400;
    };

    struct PerPathTransport {
        SubflowRuntime rt;
        double rttvar_ms = 20.0;
        uint32_t next_pseq = 1;
        uint32_t largest_acked_pseq = 0;
        uint64_t next_pace_ns = 0;
        int consec_ptos = 0;
        bool pto_armed = false;
        EventId pto_event;
        std::map<uint32_t, InflightPkt> unacked;
    };

    std::unordered_map<int, PerPathTransport> paths;
    std::deque<std::pair<uint64_t, double>> retx_queue;  // (seq, create_ms)
    std::unordered_map<uint64_t, double> seq_create_ms;
    std::unordered_set<uint64_t> acked_seqs;
    std::unordered_map<int, double> cbr_drr_credit;
    std::unordered_map<int, uint64_t> cbr_last_tx_ns;
    uint32_t next_probe_id = 1;
    uint64_t cum_fwd_tsn = 0;
    EventId tick_event;
    EventId pump_event;
    EventId cbr_event;
    EventId media_event;
    bool running = false;

    void StartApplication() override {
        running = true;
        tx_sock = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        if (ctrl->cfg.allow_ecn) {
            tx_sock->SetIpTos(ctrl->cfg.l4s_capable ? 0x01 : 0x02);  // ECT(1) for L4S, ECT(0) for Classic ECN!
        } else {
            tx_sock->SetIpTos(0x00);
        }
        tx_sock->Bind();

        ack_sock = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        ack_sock->Bind(InetSocketAddress(Ipv4Address::GetAny(), ack_port));
        ack_sock->SetRecvCallback(MakeCallback(&SapexSenderApp::HandleAck, this));

        for (int pid : ctrl->all_candidate_ids) {
            auto& pt = paths[pid];
            pt.rt.pkt_bytes = pkt_bytes;
            pt.rt.srtt_ms = 40.0;  // Strict causal initial RTT (zero topology oracle; matches Go snet_transport.go!)
            pt.rt.min_rtt_ms = 40.0;
            pt.rt.latest_rtt_ms = 40.0;
        }

        if (is_interactive_rpc) {
            StartNextRpc();
        } else if (is_media) {
            app_avail_seqs = 0;
            media_last_gen_ms = Simulator::Now().GetSeconds() * 1000.0;
            ScheduleMediaGen();
        }

        DoControlTick();
        if (is_cbr) {
            ScheduleNextCbr();
        } else {
            PumpReliable();
        }
    }

    void StopApplication() override {
        running = false;
        Simulator::Cancel(tick_event);
        Simulator::Cancel(pump_event);
        Simulator::Cancel(cbr_event);
        Simulator::Cancel(media_event);
        for (auto& kv : paths) Simulator::Cancel(kv.second.pto_event);
        if (tx_sock) tx_sock->Close();
        if (ack_sock) ack_sock->Close();
    }

    void InjectForgedScmp(const ScionEdge& ue) {
        if (!running) return;
        ctrl->OnScmpInterfaceDown(ue, Simulator::Now().GetSeconds() * 1000.0);
    }

  private:
    void AdvanceSndUna() {
        while (snd_una < next_seq && acked_seqs.count(snd_una)) ++snd_una;
    }

    void SetPathWireTos(int pid) {
        if (!ctrl->cfg.allow_ecn) {
            tx_sock->SetIpTos(0x00);
            return;
        }
        auto cc_it = ctrl->cc_state.find(pid);
        bool use_ect1 = ctrl->cfg.l4s_capable && (cc_it == ctrl->cc_state.end() || !cc_it->second.l4s_fallback);
        tx_sock->SetIpTos(use_ect1 ? 0x01 : 0x02);
    }

    void StartNextRpc() {
        if (rpcs_done >= rpc_count) {
            app_avail_seqs = next_seq - 1;
            return;
        }
        cur_rpc_start_ms = Simulator::Now().GetSeconds() * 1000.0;
        cur_rpc_end_seq = next_seq + rpc_pkts_each - 1;
        app_avail_seqs = cur_rpc_end_seq;
    }

    void ScheduleMediaGen() {
        if (!running || Simulator::Now().GetSeconds() >= stop_send_s) return;
        double gap_ms = (static_cast<double>(pkt_bytes) * 8.0) / (std::max(0.5, media_rate_mbps) * 1000.0);
        app_avail_seqs += 1;
        // Record true application frame creation time BEFORE sender queueing (honest deadline accounting!)
        seq_create_ms[app_avail_seqs] = Simulator::Now().GetSeconds() * 1000.0;
        if (stats) stats->frames_created += 1;
        PumpReliable();
        media_event = Simulator::Schedule(NanoSeconds(static_cast<uint64_t>(gap_ms * 1e6)),
                                          &SapexSenderApp::ScheduleMediaGen, this);
    }

    void DoControlTick() {
        if (!running || Simulator::Now().GetSeconds() >= stop_send_s) return;
        double now_ms = Simulator::Now().GetSeconds() * 1000.0;

        std::unordered_map<int, SubflowRuntime> sfs_rt;
        for (const auto& kv : ctrl->weights) {
            auto pit = paths.find(kv.first);
            if (pit != paths.end()) sfs_rt[kv.first] = pit->second.rt;
        }
        uint64_t rem = (app_avail_seqs >= next_seq && app_avail_seqs < (1ULL << 60)) ? (app_avail_seqs - next_seq + 1) : 0;

        auto t0 = std::chrono::steady_clock::now();
        auto probes = ctrl->SelectPathWeights(now_ms, is_cbr, is_media, cbr_rate_mbps, rwnd_pkts,
                                              pkt_bytes, stats ? stats->pkts_sent : 0, rem,
                                              stats ? stats->shadow_bytes_tx : 0, sfs_rt);
        auto t1 = std::chrono::steady_clock::now();
        if (stats) {
            double us = std::chrono::duration<double, std::micro>(t1 - t0).count();
            stats->tick_us.push_back(us);
        }

        for (const auto& po : probes) {
            SendShadowProbe(po);
        }
        for (const auto& kv : ctrl->weights) {
            auto pit = paths.find(kv.first);
            if (pit != paths.end()) {
                ctrl->EnsureCcState(kv.first, pit->second.rt, rwnd_pkts, sfs_rt);
            }
        }
        if (!is_cbr) PumpReliable();

        tick_event = Simulator::Schedule(MilliSeconds(tick_interval_ms), &SapexSenderApp::DoControlTick, this);
    }

    void SendShadowProbe(const ProbeOrder& po) {
        auto ip_it = fwd_path_ips.find(po.path_id);
        if (ip_it == fwd_path_ips.end()) return;
        uint64_t now_ns = Simulator::Now().GetNanoSeconds();
        if (po.packet_pair) {
            uint32_t pid_nonce = next_probe_id++;
            for (int k = 0; k < 4; ++k) {
                SapexPacketHeader hdr;
                hdr.flow_id = flow_id;
                hdr.path_id = static_cast<int16_t>(po.path_id);
                hdr.reply_path_id = static_cast<int16_t>(po.path_id);
                uint16_t pflag = (k == 0) ? FLAG_PAIR1 : ((k == 3) ? FLAG_PAIR2 : FLAG_PAIR_PAD);
                hdr.flags = static_cast<uint16_t>(FLAG_PROBE | pflag);
                hdr.path_seq = pid_nonce;  // Nonce links exact 4-packet Pathrate train (zero stale poisoning!)
                hdr.tx_ns = now_ns;
                uint32_t pay = (po.pair_size > hdr.GetSerializedSize()) ? (po.pair_size - hdr.GetSerializedSize()) : 12;
                Ptr<Packet> p = Create<Packet>(pay);
                p->AddHeader(hdr);
                SetPathWireTos(po.path_id);
                tx_sock->SendTo(p, 0, InetSocketAddress(ip_it->second, dst_port));
                if (stats) stats->shadow_bytes_tx += (pay + hdr.GetSerializedSize());
            }
        } else {
            SapexPacketHeader hdr;
            hdr.flow_id = flow_id;
            hdr.path_id = static_cast<int16_t>(po.path_id);
            hdr.reply_path_id = static_cast<int16_t>(po.path_id);
            hdr.flags = FLAG_PROBE;
            hdr.tx_ns = now_ns;
            Ptr<Packet> p = Create<Packet>(12);
            p->AddHeader(hdr);
            SetPathWireTos(po.path_id);
            tx_sock->SendTo(p, 0, InetSocketAddress(ip_it->second, dst_port));
            if (stats) stats->shadow_bytes_tx += (12 + hdr.GetSerializedSize());
        }
    }

    void ScheduleNextCbr() {
        if (!running || Simulator::Now().GetSeconds() >= stop_send_s) return;
        double now_ms = Simulator::Now().GetSeconds() * 1000.0;
        double scale = ctrl->GetCbrRateScale(now_ms, true, false);
        double eff_rate = std::max(0.5, cbr_rate_mbps * scale);
        double gap_ms = (static_cast<double>(pkt_bytes) * 8.0) / (eff_rate * 1000.0);

        if (!ctrl->weights.empty()) {
            // Exact Deficit Round-Robin (DRR) weighted interleaving (zero random burst clustering!)
            int chosen = ctrl->weights.begin()->first;
            double best_cred = -1e18;
            for (const auto& kv : ctrl->weights) {
                double& cr = cbr_drr_credit[kv.first];
                cr += kv.second;
                if (cr > best_cred) {
                    best_cred = cr;
                    chosen = kv.first;
                }
            }
            cbr_drr_credit[chosen] -= 1.0;

            // Clock-offset-invariant Arrival-Time Equalization:
            // When Rx timestamps are available, min_owd_win captures exact forward OWD + unknown constant clock offset,
            // so (max_owd - my_owd) cancels the clock offset identically even under asymmetric ACK return paths!
            double hold_ms = 0.0;
            if (equalize_cbr && ctrl->weights.size() >= 2) {
                bool all_owd = ctrl->cfg.allow_rx_ts;
                for (const auto& kv : ctrl->weights) {
                    auto pit = ctrl->graph.path_stats.find(kv.first);
                    if (pit == ctrl->graph.path_stats.end() || !pit->second.min_owd_win.HasVal()) {
                        all_owd = false;
                        break;
                    }
                }
                double max_d = -1e18, my_d = 0.0;
                for (const auto& kv : ctrl->weights) {
                    auto pit = ctrl->graph.path_stats.find(kv.first);
                    double de = 0.0;
                    if (all_owd) {
                        const auto& ps = pit->second;
                        de = ps.min_owd_win.Value() + ps.q_ewma_ms;
                    } else if (pit != ctrl->graph.path_stats.end() && pit->second.verified) {
                        const auto& ps = pit->second;
                        de = ps.d0_ms + ps.q_ewma_ms;
                    } else {
                        de = ctrl->PriorD0(ctrl->path_catalog.at(kv.first));
                    }
                    if (de > max_d) max_d = de;
                    if (kv.first == chosen) my_d = de;
                }
                hold_ms = std::min(150.0, std::max(0.0, max_d - my_d));
            }

            uint64_t seq = next_seq++;
            uint64_t now_ns = Simulator::Now().GetNanoSeconds();
            uint64_t target_tx_ns = now_ns + static_cast<uint64_t>(hold_ms * 1e6);
            if (equalize_cbr) {
                // Monotonic per-path holdback FIFO: newer packets NEVER overtake older held packets on the same path!
                uint64_t& last_tx = cbr_last_tx_ns[chosen];
                if (target_tx_ns <= last_tx) target_tx_ns = last_tx + 1000ULL;
                last_tx = target_tx_ns;
            }
            if (target_tx_ns > now_ns + 1000ULL) {
                Simulator::Schedule(NanoSeconds(target_tx_ns - now_ns),
                                    &SapexSenderApp::TransmitCbrPkt, this, chosen, seq, now_ns);
            } else {
                TransmitCbrPkt(chosen, seq, now_ns);
            }
        }
        cbr_event = Simulator::Schedule(NanoSeconds(static_cast<uint64_t>(gap_ms * 1e6)),
                                        &SapexSenderApp::ScheduleNextCbr, this);
    }

    void TransmitCbrPkt(int pid, uint64_t seq, uint64_t origin_ns) {
        if (!running) return;
        auto ip_it = fwd_path_ips.find(pid);
        if (ip_it == fwd_path_ips.end()) return;
        uint64_t now_ns = Simulator::Now().GetNanoSeconds();
        auto& pt = paths[pid];
        uint32_t pseq = pt.next_pseq++;

        SapexPacketHeader hdr;
        hdr.flow_id = flow_id;
        hdr.path_id = static_cast<int16_t>(pid);
        hdr.reply_path_id = static_cast<int16_t>(ctrl->ChooseCleanReturnPath(pid, static_cast<double>(now_ns) / 1e6));
        hdr.flags = FLAG_DATA;
        hdr.seq_num = seq;
        hdr.path_seq = pseq;
        hdr.tx_ns = now_ns;
        hdr.ack_sack_mask = origin_ns;  // True app generation timestamp (includes equalization holdback!)

        // Pure pkt_bytes (1400B) application payload + 60B header on top (exact parity with TCP SegmentSize=1400!)
        Ptr<Packet> pkt = Create<Packet>(pkt_bytes);
        pkt->AddHeader(hdr);
        SetPathWireTos(pid);
        tx_sock->SendTo(pkt, 0, InetSocketAddress(ip_it->second, dst_port));
        if (stats) { stats->pkts_sent += 1; stats->data_bytes_tx += pkt_bytes; }

        // Track minimal unacked map for causal CBR loss detection (RFC 8084 CB + waterfill!)
        pt.unacked[pseq] = {seq, pseq, pid, static_cast<double>(now_ns) / 1e6, static_cast<double>(origin_ns) / 1e6, pkt_bytes};
        if (!pt.pto_armed) ArmPto(pid, pt);
    }

    void PumpReliable() {
        if (!running || is_cbr || Simulator::Now().GetSeconds() >= stop_send_s) return;
        uint64_t now_ns = Simulator::Now().GetNanoSeconds();
        double now_ms = static_cast<double>(now_ns) / 1e6;

        // Causal forward delivery-time estimate across active paths (d0 + forward q_ewma + 1.5*jitter),
        // capped at 0.72 * media_deadline_ms so fresh frames ALWAYS transmit (zero telemetry deadlock!)
        // while stale sender-queued frames are cleanly skipped before wasting wire bandwidth!
        double min_owd_act = 100.0;
        for (const auto& kv : ctrl->weights) {
            auto pit = ctrl->graph.path_stats.find(kv.first);
            double est_fwd = 0.5 * paths[kv.first].rt.srtt_ms;
            if (pit != ctrl->graph.path_stats.end() && pit->second.verified) {
                const auto& pe = pit->second;
                est_fwd = std::max(est_fwd, pe.d0_ms + pe.q_ewma_ms + 1.5 * pe.jitter_ms + 3.0);
            }
            min_owd_act = std::min(min_owd_act, est_fwd);
        }
        if (is_media) {
            min_owd_act = std::min(min_owd_act, 0.72 * static_cast<double>(media_deadline_ms));
        }

        // Clean expired C2 Media retx frames causally (reliable piggybacked + 1-RTT FORWARD-TSN!)
        while (is_media && !retx_queue.empty()) {
            auto [rseq, c_ms] = retx_queue.front();
            if (acked_seqs.count(rseq)) { retx_queue.pop_front(); continue; }
            if ((now_ms - c_ms) >= 5.0 && (now_ms - c_ms) + min_owd_act > static_cast<double>(media_deadline_ms)) {
                retx_queue.pop_front();
                acked_seqs.insert(rseq);
                AdvanceSndUna();
                if (rseq > cum_fwd_tsn) cum_fwd_tsn = rseq;
                if (stats) stats->frames_missed += 1;
                SendFwdTsn(rseq);
            } else {
                break;
            }
        }
        // Also drop any queued new C2 Media frames that already expired waiting in sender queue!
        while (is_media && next_seq <= app_avail_seqs) {
            auto cit = seq_create_ms.find(next_seq);
            double c_ms = (cit != seq_create_ms.end()) ? cit->second : now_ms;
            if ((now_ms - c_ms) >= 5.0 && (now_ms - c_ms) + min_owd_act > static_cast<double>(media_deadline_ms)) {
                acked_seqs.insert(next_seq);
                if (next_seq > cum_fwd_tsn) cum_fwd_tsn = next_seq;
                if (stats) stats->frames_missed += 1;
                SendFwdTsn(next_seq);
                ++next_seq;
                AdvanceSndUna();
            } else {
                break;
            }
        }

        uint64_t earliest_next_ns = std::numeric_limits<uint64_t>::max();
        int sent_burst = 0;

        while (sent_burst < 64) {
            bool have_retx = !retx_queue.empty();
            bool have_new = (next_seq <= app_avail_seqs);
            if (!have_retx && !have_new) break;

            // Sequence-window + inflight check against W_rx flow control (only for new packets; retx can always unblock HoL!)
            uint32_t tot_inflight = 0;
            for (const auto& kv : paths) tot_inflight += kv.second.rt.inflight;
            if (!have_retx && rwnd_pkts > 0 && ((next_seq - snd_una) >= rwnd_pkts || tot_inflight >= rwnd_pkts)) break;

            // Scheduler dispatch: SAPEX W_rx+BLEST | Standalone BLEST | ECF (Lim CoNEXT'17) | Min-RTT
            int best_pid = -1;
            double best_score = 1e18;
            double min_srtt = 1e18;
            int fastest_pid = -1;
            for (const auto& kv : ctrl->weights) {
                if (paths[kv.first].rt.srtt_ms < min_srtt) {
                    min_srtt = paths[kv.first].rt.srtt_ms;
                    fastest_pid = kv.first;
                }
            }
            for (const auto& kv : ctrl->weights) {
                int pid = kv.first;
                auto& pt = paths[pid];
                auto cit = ctrl->cc_state.find(pid);
                double cwnd = (cit != ctrl->cc_state.end()) ? cit->second.cwnd : 10.0;
                double mod = ctrl->GetPacingModFactor(pid, now_ms);
                double eff_cwnd = std::max(1.0, cwnd * std::max(1.0, mod));
                if (pt.rt.inflight >= static_cast<uint32_t>(std::max(1.0, std::floor(eff_cwnd)))) continue;

                bool use_blest_chk =
                    ((ctrl->cfg.sched_algo == SchedAlgo::SapexWrx && ctrl->cfg.rk.enable_wrx_gate &&
                      ctrl->cfg.cc_engine != CcEngineType::MPQUIC_OLIA) ||
                     ctrl->cfg.sched_algo == SchedAlgo::BlestOnly);
                if (use_blest_chk && !have_retx && rwnd_pkts > 0 && ctrl->weights.size() >= 2 &&
                    pt.rt.srtt_ms > 1.15 * min_srtt) {
                    double fast_rate_pkts_ms = 0.0;
                    for (const auto& kv2 : ctrl->weights) {
                        if (kv2.first == pid || paths[kv2.first].rt.srtt_ms >= pt.rt.srtt_ms) continue;
                        auto cit2 = ctrl->cc_state.find(kv2.first);
                        if (cit2 != ctrl->cc_state.end()) fast_rate_pkts_ms += cit2->second.rate_b_ms / std::max<uint32_t>(pkt_bytes, 1);
                    }
                    double est_fast_pkts = fast_rate_pkts_ms * pt.rt.srtt_ms;
                    if (est_fast_pkts > ctrl->cfg.rk.wrx_safety * static_cast<double>(peer_rwnd_free)) continue;
                }

                // Lim et al. CoNEXT 2017 Earliest Completion First (ECF) baseline
                if (ctrl->cfg.sched_algo == SchedAlgo::Ecf && !have_retx && fastest_pid >= 0 && pid != fastest_pid) {
                    auto& fp = paths[fastest_pid];
                    auto fcit = ctrl->cc_state.find(fastest_pid);
                    double fcw = (fcit != ctrl->cc_state.end()) ? std::max(1.0, fcit->second.cwnd) : 10.0;
                    double n_rem = static_cast<double>(std::min<uint64_t>(rwnd_pkts > 0 ? rwnd_pkts : 64, 64));
                    double t_fast = (1.0 + n_rem / fcw) * fp.rt.srtt_ms;
                    if (t_fast < pt.rt.srtt_ms) continue;
                }

                if (pt.next_pace_ns > now_ns) {
                    earliest_next_ns = std::min(earliest_next_ns, pt.next_pace_ns);
                    continue;
                }
                double est_arr = 0.5 * pt.rt.srtt_ms + (have_retx ? 0.0 : (pt.rt.inflight * 0.05));
                if (est_arr < best_score) {
                    best_score = est_arr;
                    best_pid = pid;
                }
            }
            if (best_pid < 0) break;

            uint64_t seq = 0;
            double c_ms = now_ms;
            if (have_retx) {
                seq = retx_queue.front().first;
                c_ms = retx_queue.front().second;
                retx_queue.pop_front();
                if (acked_seqs.count(seq)) continue;
            } else {
                seq = next_seq++;
                auto cit = seq_create_ms.find(seq);
                if (cit != seq_create_ms.end()) {
                    c_ms = cit->second;
                } else {
                    seq_create_ms[seq] = now_ms;
                    c_ms = now_ms;
                }
            }

            TransmitReliablePkt(best_pid, seq, c_ms, now_ns);
            ++sent_burst;
        }

        if (earliest_next_ns < std::numeric_limits<uint64_t>::max() && earliest_next_ns > now_ns) {
            Simulator::Cancel(pump_event);
            pump_event = Simulator::Schedule(NanoSeconds(earliest_next_ns - now_ns), &SapexSenderApp::PumpReliable, this);
        }
    }

    void TransmitReliablePkt(int pid, uint64_t seq, double create_ms, uint64_t now_ns) {
        auto ip_it = fwd_path_ips.find(pid);
        if (ip_it == fwd_path_ips.end()) return;
        double now_ms = static_cast<double>(now_ns) / 1e6;

        auto& pt = paths[pid];
        uint32_t pseq = pt.next_pseq++;
        bool expired = (now_ms >= ctrl->path_catalog.at(pid).expiry_ms);

        // Always consume inflight, pacing, PTO, and pkts_sent even if dropped by an expired border router!
        // (Fixes silent zero-cost blackhole bug for non-draining baselines like MPQUIC-OLIA!)
        if (expired) {
            if (stats) stats->expiry_drops += 1;
        } else {
            SapexPacketHeader hdr;
            hdr.flow_id = flow_id;
            hdr.path_id = static_cast<int16_t>(pid);
            hdr.reply_path_id = static_cast<int16_t>(ctrl->ChooseCleanReturnPath(pid, now_ms));
            hdr.flags = FLAG_DATA;
            hdr.seq_num = seq;
            hdr.path_seq = pseq;
            hdr.tx_ns = now_ns;
            hdr.rx_ns = cum_fwd_tsn;  // Reliably piggyback cumulative FWD-TSN on every data packet!
            hdr.ack_sack_mask = static_cast<uint64_t>(std::max(0.0, create_ms) * 1e6);
            hdr.SetDeadlineRelMs(is_media ? media_deadline_ms : 0u);

            // Pure pkt_bytes (1400B) application payload + 60B header on top (exact parity with TCP SegmentSize=1400!)
            Ptr<Packet> pkt = Create<Packet>(pkt_bytes);
            pkt->AddHeader(hdr);
            SetPathWireTos(pid);
            tx_sock->SendTo(pkt, 0, InetSocketAddress(ip_it->second, dst_port));
        }

        pt.unacked[pseq] = {seq, pseq, pid, now_ms, create_ms, pkt_bytes};
        pt.rt.inflight = static_cast<uint32_t>(pt.unacked.size());
        if (stats) { stats->pkts_sent += 1; stats->data_bytes_tx += pkt_bytes; }

        // Exact nanosecond token-bucket pacing (zero 0.05ms ceiling -> works identically at 5M..1Gbps!)
        double rate_b_ms = 250.0;
        double cwnd_p = 10.0;
        auto cit = ctrl->cc_state.find(pid);
        if (cit != ctrl->cc_state.end()) {
            rate_b_ms = std::max(1.0, cit->second.rate_b_ms);
            cwnd_p = std::max(1.0, cit->second.cwnd);
        }
        double mod = ctrl->GetPacingModFactor(pid, now_ms);
        double base_rate = rate_b_ms;
        if (std::abs(mod - 1.0) > 1e-4) {
            double cwnd_rate = (cwnd_p * static_cast<double>(pkt_bytes)) / std::max(1.0, pt.rt.srtt_ms);
            base_rate = std::min(rate_b_ms, cwnd_rate);
        }
        double eff_rate_b_ms = std::max(1.0, base_rate * mod);
        uint64_t gap_ns = static_cast<uint64_t>(std::max(100.0, (static_cast<double>(pkt_bytes) / eff_rate_b_ms) * 1e6));
        pt.next_pace_ns = std::max(now_ns, pt.next_pace_ns) + gap_ns;

        ArmPto(pid, pt);
    }

    void SendFwdTsn(uint64_t seq) {
        if (ctrl->weights.empty()) return;
        int pid = ctrl->weights.begin()->first;
        auto ip_it = fwd_path_ips.find(pid);
        if (ip_it == fwd_path_ips.end()) return;
        SapexPacketHeader hdr;
        hdr.flow_id = flow_id;
        hdr.path_id = static_cast<int16_t>(pid);
        hdr.reply_path_id = static_cast<int16_t>(pid);
        hdr.flags = FLAG_FWD_TSN;
        hdr.seq_num = seq;
        hdr.tx_ns = Simulator::Now().GetNanoSeconds();
        Ptr<Packet> p = Create<Packet>(12);
        p->AddHeader(hdr);
        SetPathWireTos(pid);
        tx_sock->SendTo(p, 0, InetSocketAddress(ip_it->second, dst_port));
    }

    void ArmPto(int pid, PerPathTransport& pt) {
        if (pt.unacked.empty()) {
            Simulator::Cancel(pt.pto_event);
            pt.pto_armed = false;
            return;
        }
        // RFC 9002 rttvar-aware PTO with backoff: <= 250ms silent-cut failover AND zero false quarantines!
        double base_pto = std::max(24.0, 1.25 * pt.rt.srtt_ms + std::max(4.0 * pt.rttvar_ms, 8.0) + 12.0);
        double pto_ms = base_pto * std::pow(1.25, std::min(pt.consec_ptos, 3));
        Simulator::Cancel(pt.pto_event);
        pt.pto_armed = true;
        pt.pto_event = Simulator::Schedule(MilliSeconds(pto_ms), &SapexSenderApp::OnPathPto, this, pid);
    }

    void OnPathPto(int pid) {
        if (!running) return;
        auto pit = paths.find(pid);
        if (pit == paths.end()) return;
        auto& pt = pit->second;
        pt.pto_armed = false;
        if (pt.unacked.empty()) return;

        double now_ms = Simulator::Now().GetSeconds() * 1000.0;
        uint64_t now_ns = Simulator::Now().GetNanoSeconds();
        pt.consec_ptos += 1;
        uint64_t rem = (app_avail_seqs >= next_seq && app_avail_seqs < (1ULL << 60)) ? (app_avail_seqs - next_seq + 1) : 0;

        if (is_cbr) {
            // Open-loop CBR has no retransmissions; declare expired unacked packets lost for RFC 8084 CB / waterfill
            int declared = 0;
            for (auto it = pt.unacked.begin(); it != pt.unacked.end() && declared < 4;) {
                if ((now_ms - it->second.tx_ms) >= std::max(15.0, 1.35 * pt.rt.srtt_ms)) {
                    auto pkt_info = it->second;
                    it = pt.unacked.erase(it);
                    if (stats) stats->pkts_lost += 1;
                    ctrl->OnLoss(pid, now_ms, pkt_info.tx_ms, pkt_info.bytes, true, false,
                                 stats ? stats->pkts_sent : 0, rem);
                    ++declared;
                } else {
                    ++it;
                }
            }
            pt.rt.inflight = static_cast<uint32_t>(pt.unacked.size());
            if (pt.consec_ptos >= 3) {
                bool quarantined = ctrl->OnPathSilence(pid, now_ms, pkt_bytes);
                if (quarantined) {
                    if (stats && stats->first_failover_ms < 0.0) stats->first_failover_ms = now_ms;
                    pt.unacked.clear();
                    pt.rt.inflight = 0;
                    pt.consec_ptos = 0;
                    Simulator::Cancel(tick_event);
                    DoControlTick();
                    return;
                }
            }
            ArmPto(pid, pt);
            return;
        }

        // Authentic RFC 9002 §6.2.4 PTO probing for reliable traffic:
        // PTO #1 and PTO #2 send up to 2 probe packets WITHOUT declaring packets lost or cutting cwnd!
        // Cumulative ACK / SACK from the probe proves whether reverse ACKs were dropped (0 false losses)
        // or forward packets truly vanished (caught immediately by RFC 9002 packet/time threshold in HandleAck!).
        if (pt.consec_ptos <= 2) {
            std::vector<std::pair<uint64_t, double>> probes;
            probes.reserve(2);
            for (const auto& kv : pt.unacked) {
                if (!acked_seqs.count(kv.second.seq)) {
                    probes.emplace_back(kv.second.seq, kv.second.create_ms);
                    if (probes.size() >= 2) break;
                }
            }
            if (probes.empty() && !pt.unacked.empty()) {
                const auto& u0 = pt.unacked.begin()->second;
                probes.emplace_back(u0.seq, u0.create_ms);
            }
            for (const auto& pr : probes) {
                TransmitReliablePkt(pid, pr.first, pr.second, now_ns);
            }
            ArmPto(pid, pt);
            return;
        }

        // Zero-Trust Causal Silence Failover (3 consecutive PTOs = 4 unanswered probes -> dead path!)
        bool quarantined = ctrl->OnPathSilence(pid, now_ms, pkt_bytes);
        if (quarantined) {
            if (stats && stats->first_failover_ms < 0.0) stats->first_failover_ms = now_ms;
            for (const auto& kv : pt.unacked) {
                if (!acked_seqs.count(kv.second.seq)) {
                    retx_queue.emplace_back(kv.second.seq, kv.second.create_ms);
                }
            }
            pt.unacked.clear();
            pt.rt.inflight = 0;
            pt.consec_ptos = 0;
            Simulator::Cancel(tick_event);
            DoControlTick();
            return;
        }

        // N=1 single-path timeout fallback: declare expired unacked packets lost and requeue
        int declared = 0;
        for (auto it = pt.unacked.begin(); it != pt.unacked.end() && declared < 4;) {
            if ((now_ms - it->second.tx_ms) >= std::max(15.0, 1.35 * pt.rt.srtt_ms)) {
                auto pkt_info = it->second;
                it = pt.unacked.erase(it);
                if (stats) stats->pkts_lost += 1;
                if (!acked_seqs.count(pkt_info.seq)) {
                    retx_queue.emplace_back(pkt_info.seq, pkt_info.create_ms);
                }
                ctrl->OnLoss(pid, now_ms, pkt_info.tx_ms, pkt_info.bytes, false, is_media,
                             stats ? stats->pkts_sent : 0, rem);
                ++declared;
            } else {
                ++it;
            }
        }
        pt.rt.inflight = static_cast<uint32_t>(pt.unacked.size());
        pt.consec_ptos = 0;
        ArmPto(pid, pt);
        PumpReliable();
    }

    void HandleAck(Ptr<Socket> sock) {
        Ptr<Packet> pkt;
        Address from;
        while ((pkt = sock->RecvFrom(from))) {
            uint64_t now_ns = Simulator::Now().GetNanoSeconds();
            double now_ms = static_cast<double>(now_ns) / 1e6;

            SapexPacketHeader hdr;
            if (pkt->GetSize() < hdr.GetSerializedSize()) continue;
            pkt->RemoveHeader(hdr);
            if (!(hdr.flags & FLAG_ACK)) continue;

            int pid = hdr.path_id;
            auto pit = paths.find(pid);
            if (pit == paths.end()) continue;
            auto& pt = pit->second;

            double rtt_ms = (now_ns > hdr.tx_ns) ? (static_cast<double>(now_ns - hdr.tx_ns) / 1e6) : 1.0;
            double rel_owd = (ctrl->cfg.allow_rx_ts && hdr.rx_ns > 0)
                                 ? (static_cast<double>(static_cast<int64_t>(hdr.rx_ns - hdr.tx_ns)) / 1e6)
                                 : std::numeric_limits<double>::quiet_NaN();
            bool ecn_echo = ctrl->cfg.allow_ecn && hdr.GetEcnEcho();
            double pair_bw = -1.0;
            if ((hdr.flags & FLAG_PAIR2) && ctrl->cfg.allow_peer_coop && hdr.pair_disp_ns > 1000u) {
                // Exact wire bytes for 1024B UDP payload + 28B IP/UDP + 2B PPP = 1054B
                pair_bw = (1054.0 * 8.0 * 1000.0) / static_cast<double>(hdr.pair_disp_ns);
            }

            bool is_shadow = (hdr.flags & FLAG_PROBE) != 0;
            uint64_t rem = (app_avail_seqs >= next_seq && app_avail_seqs < (1ULL << 60)) ? (app_avail_seqs - next_seq + 1) : 0;
            uint32_t newly_acked_pkts = is_shadow ? 1u : 0u;

            if (!is_shadow) {
                peer_rwnd_free = hdr.ack_rwnd_free;
                pt.consec_ptos = 0;
                pt.rt.latest_rtt_ms = rtt_ms;
                pt.rt.min_rtt_ms = (pt.rt.total_acked == 0) ? rtt_ms : std::min(pt.rt.min_rtt_ms, rtt_ms);
                pt.rttvar_ms = (pt.rt.total_acked == 0) ? (0.25 * rtt_ms)
                                                        : (0.75 * pt.rttvar_ms + 0.25 * std::abs(pt.rt.srtt_ms - rtt_ms));
                pt.rt.srtt_ms = (pt.rt.total_acked == 0) ? rtt_ms : (0.875 * pt.rt.srtt_ms + 0.125 * rtt_ms);

                auto check_rpc_ack = [&](uint64_t s_num) {
                    bool inserted = acked_seqs.insert(s_num).second;
                    if (inserted) AdvanceSndUna();
                    if (inserted && is_interactive_rpc) {
                        bool done = true;
                        for (uint64_t s = cur_rpc_end_seq - rpc_pkts_each + 1; s <= cur_rpc_end_seq; ++s) {
                            if (!acked_seqs.count(s)) { done = false; break; }
                        }
                        if (done) {
                            if (stats) stats->rpc_fcts_ms.push_back(now_ms - cur_rpc_start_ms);
                            rpcs_done += 1;
                            StartNextRpc();
                        }
                    }
                };

                auto mark_acked = [&](const InflightPkt& info) {
                    newly_acked_pkts += 1;
                    pt.rt.total_acked += 1;
                    if (stats) stats->pkts_acked += 1;
                    check_rpc_ack(info.seq);
                };

                if (hdr.path_seq > pt.largest_acked_pseq) pt.largest_acked_pseq = hdr.path_seq;
                if (hdr.ack_cum_pseq > pt.largest_acked_pseq) pt.largest_acked_pseq = hdr.ack_cum_pseq;

                auto uit = pt.unacked.find(hdr.path_seq);
                if (uit != pt.unacked.end()) {
                    mark_acked(uit->second);
                    pt.unacked.erase(uit);
                } else {
                    check_rpc_ack(hdr.seq_num);
                }

                // RFC 9000 Largest-Acknowledged + 64-bit Backward ACK Bitmap BEFORE loss detection!
                // Makes unilateral RTT-only mode resilient to heavy reverse-path ACK drops & never freezes on gaps!
                if (hdr.ack_cum_pseq > 0) {
                    for (auto it = pt.unacked.begin(); it != pt.unacked.end();) {
                        uint32_t ps = it->first;
                        if (ps > hdr.ack_cum_pseq) break;
                        bool is_acked_bm = (ps == hdr.ack_cum_pseq);
                        if (!is_acked_bm) {
                            uint32_t diff = hdr.ack_cum_pseq - ps;
                            if (diff <= 64u) {
                                is_acked_bm = ((hdr.ack_sack_mask >> (diff - 1u)) & 1ULL) != 0ULL;
                            }
                        }
                        if (is_acked_bm) {
                            if (ps > pt.largest_acked_pseq) pt.largest_acked_pseq = ps;
                            mark_acked(it->second);
                            it = pt.unacked.erase(it);
                        } else {
                            ++it;
                        }
                    }
                }

                // RFC 9002 §6.1.1 Packet-Threshold (3 pseqs) + §6.1.2 Time-Threshold (9/8 * max(srtt, latest_rtt))!
                double time_thresh_ms = std::max(10.0, 1.125 * std::max(pt.rt.srtt_ms, pt.rt.latest_rtt_ms));
                while (!pt.unacked.empty() && pt.unacked.begin()->first < pt.largest_acked_pseq) {
                    const auto& front_pkt = pt.unacked.begin()->second;
                    bool pkt_th = (pt.unacked.begin()->first + 3 <= pt.largest_acked_pseq);
                    bool time_th = ((now_ms - front_pkt.tx_ms) >= time_thresh_ms);
                    if (!pkt_th && !time_th) break;
                    auto lost = front_pkt;
                    pt.unacked.erase(pt.unacked.begin());
                    if (stats) stats->pkts_lost += 1;
                    if (!is_cbr && !acked_seqs.count(lost.seq)) {
                        retx_queue.emplace_back(lost.seq, lost.create_ms);
                    }
                    ctrl->OnLoss(pid, now_ms, lost.tx_ms, lost.bytes, is_cbr, is_media,
                                 stats ? stats->pkts_sent : 0, rem);
                }
                pt.rt.inflight = static_cast<uint32_t>(pt.unacked.size());
                ArmPto(pid, pt);
            }

            std::unordered_map<int, SubflowRuntime> all_sfs;
            for (const auto& kv : ctrl->weights) {
                auto p2 = paths.find(kv.first);
                if (p2 != paths.end()) all_sfs[kv.first] = p2->second.rt;
            }
            all_sfs[pid] = pt.rt;  // Include late in-flight ACKs for recently evicted paths (matches Go buildSFsMapLocked)

            if (is_shadow || newly_acked_pkts > 0) {
                auto a0 = std::chrono::steady_clock::now();
                ctrl->OnAck(pid, now_ms, rtt_ms, rel_owd, ecn_echo, is_shadow ? 64u : pkt_bytes,
                            pair_bw, static_cast<double>(hdr.tx_ns) / 1e6, is_shadow, is_cbr, is_media,
                            rwnd_pkts, stats ? stats->pkts_sent : 0, rem, pt.rt, all_sfs, newly_acked_pkts);
                auto a1 = std::chrono::steady_clock::now();
                if (stats && !is_shadow && stats->ack_ns.size() < 200000) {
                    stats->ack_ns.push_back(std::chrono::duration<double, std::nano>(a1 - a0).count());
                }
            }

            if (!is_cbr) PumpReliable();
        }
    }
};

// ---------------------------------------------------------------------------
// 4. Algorithm Name Parsing & Helper Installation
// ---------------------------------------------------------------------------

inline bool IsNativeTcpAlgo(const std::string& algo) {
    return algo == "sp_cubic" || algo == "sp_bbr";
}

inline void ApplyAlgoConfig(const std::string& algo, ControllerConfig& ccfg) {
    ccfg.cc_engine = CcEngineType::SapexV4_Cluster;
    ccfg.curation_algo = CurationAlgo::LexV4;
    ccfg.sbd_algo = SbdAlgo::HybridV4;
    ccfg.sched_algo = SchedAlgo::SapexWrx;
    ccfg.use_oracle_path = false;
    ccfg.use_random_probe = false;

    if (algo == "sapex_v4" || algo == "p1_bbrv3q") {
        ccfg.cc_engine = CcEngineType::SapexV4_Cluster;
    } else if (algo == "sapex_v4_ext_olia" || algo == "v3_ext_olia") {
        ccfg.cc_engine = CcEngineType::SapexV4_ExtOlia;
    } else if (algo == "mp_bbrv3_uncoupled") {
        ccfg.cc_engine = CcEngineType::MP_BBRv3_Uncoupled;
        ccfg.sbd_algo = SbdAlgo::Disabled;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "mpquic_olia") {
        ccfg.cc_engine = CcEngineType::MPQUIC_OLIA;
        ccfg.sbd_algo = SbdAlgo::Disabled;
        ccfg.sched_algo = SchedAlgo::MinRtt;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "mp_balia") {
        ccfg.cc_engine = CcEngineType::MP_BALIA;
        ccfg.sbd_algo = SbdAlgo::Disabled;
        ccfg.sched_algo = SchedAlgo::MinRtt;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "mp_wvegas") {
        ccfg.cc_engine = CcEngineType::MP_WVegas;
        ccfg.sbd_algo = SbdAlgo::Disabled;
        ccfg.sched_algo = SchedAlgo::MinRtt;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "prague_mp") {
        ccfg.cc_engine = CcEngineType::Prague_MP;
        ccfg.l4s_capable = true;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "bbrv3_sp") {
        ccfg.cc_engine = CcEngineType::Draft_BBRv3_SP;
        ccfg.sbd_algo = SbdAlgo::Disabled;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "leocc_sp") {
        ccfg.cc_engine = CcEngineType::LeoCC_SP;
        ccfg.sbd_algo = SbdAlgo::Disabled;
        ccfg.rk.enable_p2_handover = false;
    } else if (algo == "rfc8382_sbd") {
        ccfg.sbd_algo = SbdAlgo::Rfc8382;
    } else if (algo == "umcc_sbd") {
        ccfg.sbd_algo = SbdAlgo::Umcc;
    } else if (algo == "oracle_sbd") {
        ccfg.sbd_algo = SbdAlgo::OracleSbd;
    } else if (algo == "oracle_path") {
        ccfg.use_oracle_path = true;
    } else if (algo == "dpp_v32") {
        ccfg.curation_algo = CurationAlgo::DppV32;
    } else if (algo == "greedy_disjoint") {
        ccfg.curation_algo = CurationAlgo::GreedyDisjoint;
    } else if (algo == "random_probe") {
        ccfg.use_random_probe = true;
    } else if (algo == "blest_only") {
        ccfg.sched_algo = SchedAlgo::BlestOnly;
    } else if (algo == "ecf_sched") {
        ccfg.sched_algo = SchedAlgo::Ecf;
    }
}

struct SapexPairHandle {
    Ptr<SapexSenderApp> sender;
    Ptr<SapexReceiverApp> receiver;
    std::shared_ptr<SapexV4Controller> ctrl;
    std::shared_ptr<TransportStats> stats;
};

SapexPairHandle InstallSapexFlow(Ptr<Node> src,
                                 Ptr<Node> dst,
                                 const ControllerConfig& ccfg,
                                 const std::vector<ScionPathInfo>& spaths,
                                 const std::unordered_map<int, MultiHopScionNetwork::PathEndpoints>& eps,
                                 uint32_t flow_id,
                                 uint16_t dst_port,
                                 uint16_t ack_port,
                                 double start_s,
                                 double stop_s,
                                 double meas_start_s,
                                 uint32_t rwnd_pkts = 0,
                                 bool is_cbr = false,
                                 double cbr_rate_mbps = 28.0,
                                 bool equalize_cbr = true,
                                 bool is_media = false,
                                 double media_rate_mbps = 12.0,
                                 uint32_t media_dl_ms = 60,
                                 bool is_rpc = false) {
    auto ctrl = std::make_shared<SapexV4Controller>(ccfg);
    ctrl->SetPaths(spaths);
    auto stats = std::make_shared<TransportStats>();

    Ptr<SapexReceiverApp> rx = CreateObject<SapexReceiverApp>();
    rx->rx_port = dst_port;
    rx->ack_port = ack_port;
    rx->rwnd_pkts = rwnd_pkts;
    rx->allow_rx_ts = ccfg.allow_rx_ts;
    rx->allow_ecn = ccfg.allow_ecn;
    rx->allow_peer_coop = ccfg.allow_peer_coop;
    rx->is_cbr = is_cbr;
    rx->is_media = is_media;
    rx->meas_start_ms = meas_start_s * 1000.0;
    rx->meas_end_ms = stop_s * 1000.0;
    rx->stats = stats;
    for (const auto& kv : eps) rx->rev_path_ips[kv.first] = kv.second.src_ip;
    dst->AddApplication(rx);
    rx->SetStartTime(Seconds(0.0));
    rx->SetStopTime(Seconds(stop_s + 0.45));

    Ptr<SapexSenderApp> tx = CreateObject<SapexSenderApp>();
    tx->flow_id = flow_id;
    tx->dst_port = dst_port;
    tx->ack_port = ack_port;
    tx->rwnd_pkts = rwnd_pkts;
    tx->is_cbr = is_cbr;
    tx->equalize_cbr = equalize_cbr;
    tx->cbr_rate_mbps = cbr_rate_mbps;
    tx->is_media = is_media;
    tx->media_rate_mbps = media_rate_mbps;
    tx->media_deadline_ms = media_dl_ms;
    tx->is_interactive_rpc = is_rpc;
    tx->stop_send_s = stop_s;
    tx->ctrl = ctrl;
    tx->stats = stats;
    for (const auto& kv : eps) tx->fwd_path_ips[kv.first] = kv.second.dst_ip;
    src->AddApplication(tx);
    tx->SetStartTime(Seconds(start_s));
    tx->SetStopTime(Seconds(stop_s + 0.4));

    return {tx, rx, ctrl, stats};
}

// ---------------------------------------------------------------------------
// 5. JSON Result Emitter
// ---------------------------------------------------------------------------

void PrintJsonMetrics(const std::string& scenario,
                      const std::string& subcase,
                      const std::string& algo,
                      uint32_t seed,
                      const std::map<std::string, double>& m) {
    std::cout << "{\"scenario\":\"" << scenario << "\",\"subcase\":\"" << subcase
              << "\",\"algo\":\"" << algo << "\",\"seed\":" << seed << ",\"metrics\":{";
    bool first = true;
    for (const auto& kv : m) {
        if (!first) std::cout << ",";
        first = false;
        double v = std::isfinite(kv.second) ? kv.second : -1.0;
        std::cout << "\"" << kv.first << "\":" << std::fixed << std::setprecision(4) << v;
    }
    std::cout << "}}\n";
}

// ---------------------------------------------------------------------------
// 6. Scenario Implementations (T2-1 .. T2-10)
// ---------------------------------------------------------------------------

// Shared helper to build an opaque multi-hop intra-AS shared bottleneck topology:
//   loc == "transit": Src -> BR_s -> [Core1 -> Core2 (bottleneck!)] -> BR_d -> Dst (2..K disjoint border paths share hidden Core1->Core2!)
//   loc == "src":     Src -> [SrcCore1 -> SrcCore2 (bottleneck!)] -> BR_s0/1 -> Transit0/1 -> Dst
//   loc == "dst":     Src -> Transit0/1 -> BR_d0/1 -> [DstCore1 -> DstCore2 (bottleneck!)] -> Dst
struct OpaqueBottleneckTopo {
    MultiHopScionNetwork net;
    Ptr<Node> sapex_src, sapex_dst;
    Ptr<Node> comp_src, comp_dst;
    std::vector<ScionPathInfo> spaths;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    std::vector<Ptr<Node>> comp_nodes;
    std::vector<LinkHandle> comp_links;
    LinkHandle bottleneck_link;
};

void BuildOpaqueBottleneckTopo(OpaqueBottleneckTopo& t,
                               int n_paths,
                               const std::string& loc,
                               double rate_mbps,
                               double base_owd_ms,
                               const std::string& qkind,
                               uint32_t q_pkts,
                               double comp_owd_ms = -1.0,
                               double path1_extra_pre_ms = 0.0,
                               double b_del_override = -1.0) {
    if (comp_owd_ms < 0.0) comp_owd_ms = base_owd_ms;
    t.sapex_src = t.net.CreateNode();
    t.sapex_dst = t.net.CreateNode();
    t.comp_src = t.net.CreateNode();
    t.comp_dst = t.net.CreateNode();

    // Hidden internal bottleneck hop (CoreA -> CoreB) inside chosen AS!
    Ptr<Node> core_a = t.net.CreateNode();
    Ptr<Node> core_b = t.net.CreateNode();
    double b_del = (b_del_override > 0.0) ? b_del_override : std::max(2.0, 0.25 * base_owd_ms);
    t.bottleneck_link = t.net.AddLink(core_a, core_b, rate_mbps, b_del, qkind, q_pkts);

    // Subtract exact internal 1ms border-router hop delays so ALL 3 locations (src, dst, transit)
    // AND native TCP competitors experience IDENTICAL base propagation OWD (zero 10% RTT bias!).
    double access_rate = std::max(500.0, 10.0 * rate_mbps);

    for (int i = 0; i < n_paths; ++i) {
        Ptr<Node> br_in = t.net.CreateNode();
        Ptr<Node> br_out = t.net.CreateNode();

        std::vector<Ptr<Node>> hn;
        std::vector<LinkHandle> hl;
        if (loc == "src") {
            double pre_src = 1.0 + ((i == 1 && path1_extra_pre_ms > 0.0) ? path1_extra_pre_ms : 0.0);
            double post_d = std::max(1.0, base_owd_ms - b_del - 3.0);
            auto l0 = t.net.AddLink(t.sapex_src, core_a, access_rate, pre_src);
            auto l1 = t.net.AddLink(core_b, br_in, access_rate, 1.0);
            auto l2 = t.net.AddLink(br_in, br_out, access_rate, post_d);
            auto l3 = t.net.AddLink(br_out, t.sapex_dst, access_rate, 1.0);
            hn = {t.sapex_src, core_a, core_b, br_in, br_out, t.sapex_dst};
            hl = {l0, t.bottleneck_link, l1, l2, l3};
        } else if (loc == "dst") {
            double pre_d = std::max(1.0, base_owd_ms - b_del - 3.0) +
                           ((i == 1 && path1_extra_pre_ms > 0.0) ? path1_extra_pre_ms : 0.0);
            auto l0 = t.net.AddLink(t.sapex_src, br_in, access_rate, 1.0);
            auto l1 = t.net.AddLink(br_in, br_out, access_rate, pre_d);
            auto l2 = t.net.AddLink(br_out, core_a, access_rate, 1.0);
            auto l3 = t.net.AddLink(core_b, t.sapex_dst, access_rate, 1.0);
            hn = {t.sapex_src, br_in, br_out, core_a, core_b, t.sapex_dst};
            hl = {l0, l1, l2, t.bottleneck_link, l3};
        } else {
            // Transit AS hides CoreA -> CoreB! Both paths enter/exit via DISJOINT border interfaces!
            double r_tr = std::max(2.0, base_owd_ms - b_del - 2.0);
            double pre_d = 0.5 * r_tr + ((i == 1 && path1_extra_pre_ms > 0.0) ? path1_extra_pre_ms : 0.0);
            double post_d = 0.5 * r_tr;
            auto l0 = t.net.AddLink(t.sapex_src, br_in, access_rate, pre_d);
            auto l1 = t.net.AddLink(br_in, core_a, access_rate, 1.0);
            auto l2 = t.net.AddLink(core_b, br_out, access_rate, 1.0);
            auto l3 = t.net.AddLink(br_out, t.sapex_dst, access_rate, post_d);
            hn = {t.sapex_src, br_in, core_a, core_b, br_out, t.sapex_dst};
            hl = {l0, l1, t.bottleneck_link, l2, l3};
        }
        t.eps[i] = t.net.RegisterScionPath(t.sapex_src, t.sapex_dst, i, hn, hl);

        // SCION sees ONLY disjoint border interfaces (completely blind to CoreA -> CoreB!)
        ScionPathInfo sp;
        sp.path_id = i;
        sp.dst_as = 99;
        uint16_t if_a = static_cast<uint16_t>(10 + i);
        uint16_t if_b = static_cast<uint16_t>(20 + i);
        uint32_t mid_as = (loc == "transit") ? 20 : static_cast<uint32_t>(30 + i);
        sp.dir_edges = {{1, if_a, mid_as, if_a}, {mid_as, if_b, 99, if_b}};
        t.spaths.push_back(sp);
    }

    // Competitor traverses the EXACT same hidden CoreA -> CoreB bottleneck!
    double c_rem = std::max(2.0, comp_owd_ms - b_del);
    auto cl0 = t.net.AddLink(t.comp_src, core_a, access_rate, 0.5 * c_rem);
    auto cl1 = t.net.AddLink(core_b, t.comp_dst, access_rate, 0.5 * c_rem);
    t.comp_nodes = {t.comp_src, core_a, core_b, t.comp_dst};
    t.comp_links = {cl0, t.bottleneck_link, cl1};
}

// Helper: populate standard metrics from SapexPairHandle
void FillBasicSapexMetrics(std::map<std::string, double>& out,
                           const SapexPairHandle& h,
                           double meas_dur_s) {
    if (h.receiver) h.receiver->FlushHol(Simulator::Now().GetSeconds() * 1000.0);
    out["goodput_mbps"] = (static_cast<double>(h.stats->unique_bytes_meas) * 8.0) / (std::max(0.1, meas_dur_s) * 1e6);
    out["p50_owd_ms"] = Percentile(h.stats->pkt_delays_ms, 50.0);
    out["p95_owd_ms"] = Percentile(h.stats->pkt_delays_ms, 95.0);
    out["p99_owd_ms"] = Percentile(h.stats->pkt_delays_ms, 99.0);
    out["loss_pct"] = (h.stats->pkts_sent > 0) ? (100.0 * static_cast<double>(h.stats->pkts_lost) / h.stats->pkts_sent) : 0.0;
    out["probe_pct"] = (h.stats->data_bytes_tx > 0) ? (100.0 * static_cast<double>(h.stats->shadow_bytes_tx) / h.stats->data_bytes_tx) : 0.0;
    out["tick_us_mean"] = h.stats->tick_us.empty() ? 0.0 : (std::accumulate(h.stats->tick_us.begin(), h.stats->tick_us.end(), 0.0) / h.stats->tick_us.size());
    out["tick_us_p95"] = Percentile(h.stats->tick_us, 95.0);
    out["ack_ns_mean"] = h.stats->ack_ns.empty() ? 0.0 : (std::accumulate(h.stats->ack_ns.begin(), h.stats->ack_ns.end(), 0.0) / h.stats->ack_ns.size());
    out["ack_ns_p95"] = Percentile(h.stats->ack_ns, 95.0);
    out["mem_kb"] = static_cast<double>(h.ctrl->EstimateMemoryBytes()) / 1024.0;
    out["hol_stall_ms"] = h.stats->hol_stall_ms;
    out["reassembly_p95_ms"] = Percentile(h.stats->reassembly_delays_ms, 95.0);
    out["rx_rwnd_drops"] = static_cast<double>(h.stats->rx_rwnd_drops);
    out["sbd_epochs"] = static_cast<double>(h.ctrl->graph.lockin_epochs_run);
    out["sbd_passive_evals"] = static_cast<double>(h.ctrl->graph.passive_evals);
    out["sbd_eligible"] = (h.ctrl->graph.lockin_epochs_run > 0 || h.ctrl->graph.passive_evals > 0 ||
                           (h.ctrl->cfg.sbd_algo == SbdAlgo::OracleSbd && h.ctrl->working_set.size() >= 2)) ? 1.0 : 0.0;
    out["sbd_active_confirmed"] = static_cast<double>(h.ctrl->graph.lockin_confirmed_pairs);
    out["sbd_passive_confirmed"] = static_cast<double>(h.ctrl->graph.passive_confirmed_pairs);
    out["sbd_confirmed"] = static_cast<double>(h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs);
    out["sbd_exonerated"] = static_cast<double>(h.ctrl->graph.exonerated_disjoint_pairs);
    out["sbd_soft_exonerated"] = static_cast<double>(h.ctrl->graph.soft_exonerated_pairs);
    out["sbd_soft_vetoes"] = static_cast<double>(h.ctrl->graph.soft_exon_vetoes);
    out["sbd_soft_revokes"] = static_cast<double>(h.ctrl->graph.soft_exon_revokes);
    out["sbl_edges"] = static_cast<double>(h.ctrl->graph.edge_suspicion.size());
    int p3_ex = 0, p3_rv = 0;
    for (const auto& kv : h.ctrl->cc_state) {
        p3_ex += kv.second.p3_guard.exon_count;
        p3_rv += kv.second.p3_guard.revoke_count;
    }
    out["p3_exons"] = static_cast<double>(p3_ex);
    out["p3_revokes"] = static_cast<double>(p3_rv);
}

// Helper: realistic 4G/5G RLC-AM / HARQ in-order retransmission burst stalls on a P2P radio link
// (pauses serialization to 0.45 Mbps for stochastic [min_dur_ms, max_dur_ms] stalls -> 25..55 ms clumped OWD bursts,
// zero artificial reordering, zero extra ns-3 module dependency).
void ScheduleRlcAmStalls(Ptr<PointToPointNetDevice> dev,
                         double normal_mbps,
                         double sim_s,
                         double rate_hz,
                         double min_dur_ms,
                         double max_dur_ms,
                         std::mt19937& rng) {
    if (!dev || rate_hz <= 0.0) return;
    std::ostringstream ns;
    ns << std::fixed << std::setprecision(3) << normal_mbps << "Mbps";
    DataRate normal_dr(ns.str());
    DataRate stall_dr("0.45Mbps");
    std::exponential_distribution<double> gap_d(rate_hz);
    std::uniform_real_distribution<double> dur_d(min_dur_ms * 0.001, max_dur_ms * 0.001);
    double t = 0.30 + gap_d(rng);
    while (t < sim_s - 0.15) {
        double dur = dur_d(rng);
        Simulator::Schedule(Seconds(t), [dev, stall_dr]() { dev->SetDataRate(stall_dr); });
        Simulator::Schedule(Seconds(t + dur), [dev, normal_dr]() { dev->SetDataRate(normal_dr); });
        t += dur + gap_d(rng);
    }
}

// --- T2-1: N=1 Path-Count Agnostic Check ---
void RunT2_1(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    std::mt19937 rng(seed * 2654435761u + 17u);
    double t_start = SeedUniform(rng, 0.05, 0.35);
    double delay_jit = SeedUniform(rng, -0.5, 0.5);

    MultiHopScionNetwork net;
    auto s = net.CreateNode(), b1 = net.CreateNode(), c1 = net.CreateNode(), c2 = net.CreateNode(), b2 = net.CreateNode(), d = net.CreateNode();
    double rate = (subcase == "cbr55_cb") ? 30.0 : 50.0;
    double err = (subcase == "wire1") ? 0.01 : 0.0;
    uint32_t qp = (subcase == "cbr55_cb") ? 40 : 120;
    auto l0 = net.AddLink(s, b1, 500.0, 2.0);
    auto l1 = net.AddLink(b1, c1, 500.0, 4.0);
    auto l2 = net.AddLink(c1, c2, rate, 8.0 + delay_jit, "fifo", qp, err);
    auto l3 = net.AddLink(c2, b2, 500.0, 4.0);
    auto l4 = net.AddLink(b2, d, 500.0, 2.0);
    std::vector<Ptr<Node>> hn = {s, b1, c1, c2, b2, d};
    std::vector<LinkHandle> hl = {l0, l1, l2, l3, l4};

    std::map<std::string, double> out;
    double sim_s = 10.0, meas_s = 2.0;
    if (IsNativeTcpAlgo(algo)) {
        auto tf = net.AddTcpFlow(s, d, hn, hl, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        out["goodput_mbps"] = tf->GetGoodputMbps();
        out["probe_pct"] = 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("T2-1", subcase, algo, seed, out);
        return;
    }

    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    eps[0] = net.RegisterScionPath(s, d, 0, hn, hl);
    ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 99; sp.dir_edges = {{1, 1, 20, 1}, {20, 2, 99, 2}};
    bool is_cbr = (subcase == "cbr55_cb");
    if (is_cbr) ccfg.traffic_class = TrafficClass::ConstantRate;
    auto h = InstallSapexFlow(s, d, ccfg, {sp}, eps, 1, 9000, 9100, t_start, sim_s, meas_s, 0, is_cbr, 55.0);
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    out["cb_scale"] = h.ctrl->cb_scale;
    Simulator::Destroy();
    PrintJsonMetrics("T2-1", subcase, algo, seed, out);
}

// --- T2-2: Opaque Multi-Hop Intra-AS vs Real ns-3 TcpCubic Across 7 Queue Disciplines ---
void RunT2_2(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: deep_fifo | shallow_15p | shallow_qbdp | codel_ecn | fq_codel | pie_ecn | l4s_codel | src_as | dst_as | nc4
    std::mt19937 rng(seed * 2654435761u + 17u);
    double sapex_start = SeedUniform(rng, 0.05, 0.45);
    double comp_start = SeedUniform(rng, 0.05, 0.45);

    std::string loc = "transit";
    std::string qkind = "fifo";
    uint32_t qp = 250;  // ~1.5 BDP at 50M, 40ms RTT (1 BDP ~ 178 pkts)
    int n_paths = 2;
    bool use_ecn = false;
    if (subcase == "shallow_15p") { qp = 15; }
    else if (subcase == "shallow_qbdp") { qp = 45; }
    else if (subcase == "codel_ecn") { qkind = "codel_ecn"; qp = 250; use_ecn = true; }
    else if (subcase == "fq_codel") { qkind = "fq_codel"; qp = 250; use_ecn = true; }
    else if (subcase == "pie_ecn") { qkind = "pie_ecn"; qp = 250; use_ecn = true; }
    else if (subcase == "l4s_codel") {
        qkind = "l4s_codel"; qp = 250; use_ecn = true;
        // RFC 9331 compliance: ONLY L4S/Prague-capable CC (sapex_v4/prague_mp) sends ECT(1); Classic CCs send ECT(0)!
        ccfg.l4s_capable = (algo == "sapex_v4" || algo == "prague_mp" || algo == "p1_bbrv3q");
    }
    else if (subcase == "src_as") { loc = "src"; }
    else if (subcase == "dst_as") { loc = "dst"; }
    else if (subcase == "nc4") { n_paths = 4; }
    ccfg.allow_ecn = ccfg.allow_ecn && use_ecn;

    OpaqueBottleneckTopo t;
    BuildOpaqueBottleneckTopo(t, n_paths, loc, 50.0, 20.0, qkind, qp);
    double sim_s = 16.0, meas_s = 4.0;
    auto comp = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, "TcpCubic", 5001, comp_start, sim_s, meas_s, use_ecn);

    std::map<std::string, double> out;
    if (IsNativeTcpAlgo(algo)) {
        auto s2 = t.net.CreateNode(), d2 = t.net.CreateNode();
        auto l0 = t.net.AddLink(s2, t.bottleneck_link.u, 500.0, 7.5);
        auto l1 = t.net.AddLink(t.bottleneck_link.v, d2, 500.0, 7.5);
        auto pf = t.net.AddTcpFlow(s2, d2, {s2, t.bottleneck_link.u, t.bottleneck_link.v, d2}, {l0, t.bottleneck_link, l1},
                                   algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5002, sapex_start, sim_s, meas_s, use_ecn);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        double pg = pf->GetGoodputMbps(), cg = comp->GetGoodputMbps();
        out["goodput_mbps"] = pg;
        out["comp_mbps"] = cg;
        out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("T2-2", subcase, algo, seed, out);
        return;
    }

    auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, sapex_start, sim_s, meas_s);
    if (ccfg.sbd_algo == SbdAlgo::OracleSbd) {
        int np_o = static_cast<int>(t.spaths.size());
        for (int i = 0; i < np_o; ++i)
            for (int j = i + 1; j < np_o; ++j)
                h.ctrl->oracle_shared_pairs.insert(PathPairKey(i, j));
    }
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    double pg = out["goodput_mbps"], cg = comp->GetGoodputMbps();
    out["comp_mbps"] = cg;
    out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
    Simulator::Destroy();
    PrintJsonMetrics("T2-2", subcase, algo, seed, out);
}

// --- T2-3: vs Real ns-3 TcpBbr (v1), Draft-Exact BBRv3, Mixed CUBIC+BBR, Hetero RTT, 12-Flow Stress ---
void RunT2_3(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: vs_bbr_fifo | vs_bbr_fqcodel | vs_bbr_codel | vs_bbr3_fifo | mixed_cubic_bbr | hetero_rtt | multi12_cubic | multi12_bbr
    std::mt19937 rng(seed * 2654435761u + 17u);
    std::string qkind = "fifo";
    uint32_t qp = 250;
    bool use_ecn = false;
    double rate = 50.0;
    double comp_owd = 20.0;
    if (subcase == "vs_bbr_fqcodel") { qkind = "fq_codel"; use_ecn = true; }
    else if (subcase == "vs_bbr_codel") { qkind = "codel_ecn"; use_ecn = true; }
    else if (subcase == "hetero_rtt") { comp_owd = 50.0; }  // 20ms OWD (40ms RTT) vs 50ms OWD (100ms RTT)!
    else if (subcase == "multi12_cubic" || subcase == "multi12_bbr") { rate = 120.0; qp = 400; }
    ccfg.allow_ecn = ccfg.allow_ecn && use_ecn;

    double sim_s = 18.0, meas_s = 5.0;
    std::map<std::string, double> out;

    if (subcase == "multi12_cubic" || subcase == "multi12_bbr") {
        // 12 concurrent flows: 6 SAPEX (2-path each) vs 6 TcpCubic or 6 TcpBbr on shared opaque bottleneck!
        MultiHopScionNetwork net;
        auto ca = net.CreateNode(), cb = net.CreateNode();
        auto bl = net.AddLink(ca, cb, rate, 5.0, "fifo", qp);
        std::vector<SapexPairHandle> sapex_flows;
        std::vector<std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle>> tcp_flows;

        for (int f = 0; f < 6; ++f) {
            double s_t0 = SeedUniform(rng, 0.05, 0.85);
            double c_t0 = SeedUniform(rng, 0.05, 0.85);
            auto s = net.CreateNode(), d = net.CreateNode();
            std::vector<ScionPathInfo> sps;
            std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
            for (int p = 0; p < 2; ++p) {
                auto b1 = net.CreateNode(), b2 = net.CreateNode();
                auto l0 = net.AddLink(s, b1, 500.0, 6.0);
                auto l1 = net.AddLink(b1, ca, 500.0, 1.0);
                auto l2 = net.AddLink(cb, b2, 500.0, 1.0);
                auto l3 = net.AddLink(b2, d, 500.0, 6.0);
                int pid = f * 2 + p;
                eps[pid] = net.RegisterScionPath(s, d, pid, {s, b1, ca, cb, b2, d}, {l0, l1, bl, l2, l3});
                ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99;
                sp.dir_edges = {{1, static_cast<uint16_t>(10 + p), 20, static_cast<uint16_t>(10 + p)},
                                {20, static_cast<uint16_t>(20 + p), 99, static_cast<uint16_t>(20 + p)}};
                sps.push_back(sp);
            }
            auto cf = ccfg;
            cf.seed = seed * 100 + f;
            sapex_flows.push_back(InstallSapexFlow(s, d, cf, sps, eps, f + 1, 9000 + f, 9100 + f, s_t0, sim_s, meas_s));

            auto cs = net.CreateNode(), cd = net.CreateNode();
            auto cl0 = net.AddLink(cs, ca, 500.0, 7.0);
            auto cl1 = net.AddLink(cb, cd, 500.0, 7.0);
            tcp_flows.push_back(net.AddTcpFlow(cs, cd, {cs, ca, cb, cd}, {cl0, bl, cl1},
                                               subcase == "multi12_bbr" ? "TcpBbr" : "TcpCubic",
                                               5100 + f, c_t0, sim_s, meas_s, false));
        }
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        double s_tot = 0.0, c_tot = 0.0;
        std::vector<double> rates_all;
        for (const auto& h : sapex_flows) {
            double g = (static_cast<double>(h.stats->unique_bytes_meas) * 8.0) / ((sim_s - meas_s) * 1e6);
            s_tot += g; rates_all.push_back(g);
        }
        for (const auto& tf : tcp_flows) {
            double g = tf->GetGoodputMbps();
            c_tot += g; rates_all.push_back(g);
        }
        double sum_x = 0.0, sum_x2 = 0.0;
        for (double x : rates_all) { sum_x += x; sum_x2 += x * x; }
        out["goodput_mbps"] = s_tot;
        out["comp_mbps"] = c_tot;
        out["share_pct"] = (s_tot + c_tot > 0.01) ? (100.0 * s_tot / (s_tot + c_tot)) : 0.0;
        out["jain_fairness"] = (sum_x2 > 1e-9) ? ((sum_x * sum_x) / (rates_all.size() * sum_x2)) : 1.0;
        Simulator::Destroy();
        PrintJsonMetrics("T2-3", subcase, algo, seed, out);
        return;
    }

    double sapex_start = SeedUniform(rng, 0.05, 0.55);
    double comp1_start = SeedUniform(rng, 0.05, 0.55);
    double comp2_start = SeedUniform(rng, 0.05, 0.55);

    OpaqueBottleneckTopo t;
    BuildOpaqueBottleneckTopo(t, 2, "transit", rate, 20.0, qkind, qp, comp_owd);

    std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle> comp_tcp1, comp_tcp2;
    SapexPairHandle comp_bbr3;
    bool has_bbr3_comp = (subcase == "vs_bbr3_fifo");

    if (has_bbr3_comp) {
        ControllerConfig b3cfg;
        b3cfg.cc_engine = CcEngineType::Draft_BBRv3_SP;
        b3cfg.allow_ecn = use_ecn;
        b3cfg.seed = seed + 999;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> ceps;
        ceps[100] = t.net.RegisterScionPath(t.comp_src, t.comp_dst, 100, t.comp_nodes, t.comp_links);
        ScionPathInfo csp; csp.path_id = 100; csp.dst_as = 99; csp.dir_edges = {{2, 1, 20, 1}, {20, 2, 99, 2}};
        comp_bbr3 = InstallSapexFlow(t.comp_src, t.comp_dst, b3cfg, {csp}, ceps, 2, 9200, 9300, comp1_start, sim_s, meas_s);
    } else if (subcase == "mixed_cubic_bbr") {
        comp_tcp1 = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, "TcpCubic", 5001, comp1_start, sim_s, meas_s, use_ecn);
        auto bs = t.net.CreateNode(), bd = t.net.CreateNode();
        auto bl0 = t.net.AddLink(bs, t.bottleneck_link.u, 500.0, 7.5);
        auto bl1 = t.net.AddLink(t.bottleneck_link.v, bd, 500.0, 7.5);
        comp_tcp2 = t.net.AddTcpFlow(bs, bd, {bs, t.bottleneck_link.u, t.bottleneck_link.v, bd}, {bl0, t.bottleneck_link, bl1}, "TcpBbr", 5002, comp2_start, sim_s, meas_s, false);
    } else {
        comp_tcp1 = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, "TcpBbr", 5001, comp1_start, sim_s, meas_s, false);
    }

    auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, sapex_start, sim_s, meas_s);
    if (ccfg.sbd_algo == SbdAlgo::OracleSbd) {
        int np_o = static_cast<int>(t.spaths.size());
        for (int i = 0; i < np_o; ++i)
            for (int j = i + 1; j < np_o; ++j)
                h.ctrl->oracle_shared_pairs.insert(PathPairKey(i, j));
    }
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    double pg = out["goodput_mbps"];
    double cg = 0.0;
    if (has_bbr3_comp) {
        cg = (static_cast<double>(comp_bbr3.stats->unique_bytes_meas) * 8.0) / ((sim_s - meas_s) * 1e6);
    } else if (subcase == "mixed_cubic_bbr") {
        double c1 = comp_tcp1->GetGoodputMbps(), c2 = comp_tcp2->GetGoodputMbps();
        out["cubic_mbps"] = c1;
        out["bbr_mbps"] = c2;
        cg = c1 + c2;
    } else {
        cg = comp_tcp1->GetGoodputMbps();
    }
    out["comp_mbps"] = cg;
    out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
    Simulator::Destroy();
    PrintJsonMetrics("T2-3", subcase, algo, seed, out);
}

// --- T2-4: Real 802.11ax Wi-Fi, 3% i.i.d., Gilbert-Elliott, LEO ±30ms Handover, Cap Swing, TBF Policer ---
void RunT2_4(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    std::mt19937 rng(seed * 2654435761u + 17u);
    double t_start = SeedUniform(rng, 0.08, 0.40);
    double cont_start = SeedUniform(rng, 0.08, 0.40);
    MultiHopScionNetwork net;
    std::map<std::string, double> out;
    double sim_s = 12.0, meas_s = 2.0;

    if (subcase == "wifi_80211ax") {
        // Real IEEE 802.11ax STA <-> AP (with stochastic contending STA generating real EDCA MAC jitter!) -> Multi-hop Transit AS -> Dst
        auto sta = net.CreateNode(), ap = net.CreateNode(), cont = net.CreateNode();
        auto c1 = net.CreateNode(), c2 = net.CreateNode(), dst = net.CreateNode();
        auto wh = net.AddWifi80211axLink(sta, ap, cont);
        auto l1 = net.AddLink(ap, c1, 200.0, 5.0);
        auto l2 = net.AddLink(c1, c2, 100.0, 8.0, "fq_codel", 200);
        auto l3 = net.AddLink(c2, dst, 200.0, 5.0);

        // Stochastic contending Wi-Fi STA bursty cross-traffic to AP!
        PacketSinkHelper sh("ns3::UdpSocketFactory", InetSocketAddress(Ipv4Address::GetAny(), 8800));
        auto sa = sh.Install(ap); sa.Start(Seconds(0.0)); sa.Stop(Seconds(sim_s + 0.5));
        OnOffHelper ooh("ns3::UdpSocketFactory", InetSocketAddress(wh.ip_ap, 8800));
        ooh.SetAttribute("DataRate", StringValue("15Mbps"));
        ooh.SetAttribute("PacketSize", UintegerValue(1200));
        ooh.SetAttribute("OnTime", StringValue("ns3::ExponentialRandomVariable[Mean=0.15]"));
        ooh.SetAttribute("OffTime", StringValue("ns3::ExponentialRandomVariable[Mean=0.25]"));
        auto ca = ooh.Install(cont); ca.Start(Seconds(cont_start)); ca.Stop(Seconds(sim_s));

        // Route STA -> AP -> c1 -> c2 -> dst via /32 loopback aliases
        Ipv4Address dip = MultiHopScionNetwork::AddLoopbackAlias(dst, "10.200.0.1");
        Ipv4Address sip = MultiHopScionNetwork::AddLoopbackAlias(sta, "10.210.0.1");
        net.static_routing.GetStaticRouting(sta->GetObject<Ipv4>())->AddHostRouteTo(dip, wh.ip_ap, wh.if_sta);
        net.InstallChainRoute({ap, c1, c2, dst}, {l1, l2, l3}, dip);
        net.InstallChainRoute({dst, c2, c1, ap}, {l3, l2, l1}, sip);
        net.static_routing.GetStaticRouting(ap->GetObject<Ipv4>())->AddHostRouteTo(sip, wh.ip_sta, wh.if_ap);

        if (IsNativeTcpAlgo(algo)) {
            // Honest 6 MiB TCP buffers (= 12x BDP on 802.11ax, fixes ns-3 128 KiB default!)
            Config::SetDefault("ns3::TcpSocket::RcvBufSize", UintegerValue(6291456));
            Config::SetDefault("ns3::TcpSocket::SndBufSize", UintegerValue(6291456));
            TypeId tid = (algo == "sp_bbr") ? TcpBbr::GetTypeId() : TcpCubic::GetTypeId();
            sta->GetObject<TcpL4Protocol>()->SetAttribute("SocketType", TypeIdValue(tid));
            dst->GetObject<TcpL4Protocol>()->SetAttribute("SocketType", TypeIdValue(tid));
            Ipv4Address tcp_dip = l3.ip_v;
            Ipv4Address tcp_sip = wh.ip_sta;
            net.static_routing.GetStaticRouting(sta->GetObject<Ipv4>())->AddHostRouteTo(tcp_dip, wh.ip_ap, wh.if_sta);
            net.InstallChainRoute({ap, c1, c2, dst}, {l1, l2, l3}, tcp_dip);
            net.InstallChainRoute({dst, c2, c1, ap}, {l3, l2, l1}, tcp_sip);
            PacketSinkHelper tsh("ns3::TcpSocketFactory", InetSocketAddress(Ipv4Address::GetAny(), 5000));
            auto tsa = tsh.Install(dst); tsa.Start(Seconds(0.0)); tsa.Stop(Seconds(sim_s + 0.5));
            BulkSendHelper bh("ns3::TcpSocketFactory", InetSocketAddress(tcp_dip, 5000));
            bh.SetAttribute("MaxBytes", UintegerValue(0));
            auto bsa = bh.Install(sta); bsa.Start(Seconds(t_start)); bsa.Stop(Seconds(sim_s));
            Ptr<PacketSink> psink = DynamicCast<PacketSink>(tsa.Get(0));
            uint64_t b0 = 0, b1 = 0;
            Simulator::Schedule(Seconds(meas_s), [&]() { b0 = psink->GetTotalRx(); });
            Simulator::Schedule(Seconds(sim_s), [&]() { b1 = psink->GetTotalRx(); });
            Simulator::Stop(Seconds(sim_s + 0.5));
            Simulator::Run();
            out["goodput_mbps"] = (static_cast<double>(b1 >= b0 ? (b1 - b0) : 0) * 8.0) / ((sim_s - meas_s) * 1e6);
            Simulator::Destroy();
            PrintJsonMetrics("T2-4", subcase, algo, seed, out);
            return;
        }

        ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 99; sp.dir_edges = {{1, 1, 20, 1}, {20, 2, 99, 2}};
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = {dip, sip};
        auto h = InstallSapexFlow(sta, dst, ccfg, {sp}, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        Simulator::Destroy();
        PrintJsonMetrics("T2-4", subcase, algo, seed, out);
        return;
    }

    // v4.1 CE-10: Dual-NIC Mobile Wi-Fi + 4G/5G RLC-AM Disjoint & Shared Destination-AS Counterexample!
    if (subcase == "wifi_5g_disjoint" || subcase == "wifi_5g_dst_bn") {
        sim_s = 30.0;
        meas_s = 8.0;
        ccfg.k_max = 2;
        auto s = net.CreateNode(), d = net.CreateNode();
        auto c_s0 = net.CreateNode(), c_d0 = net.CreateNode();
        std::vector<ScionPathInfo> sps;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        std::vector<std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle>> comps;

        if (subcase == "wifi_5g_disjoint") {
            // Disjoint Wi-Fi (30M, 16ms RTT, 50p FIFO + CUBIC) + 4G/5G (25M, 80ms RTT, 120p FIFO + RLC-AM stalls + CUBIC)
            auto w1 = net.CreateNode(), w2 = net.CreateNode();
            auto g1 = net.CreateNode(), g2 = net.CreateNode();
            auto c_s1 = net.CreateNode(), c_d1 = net.CreateNode();
            auto lw0 = net.AddLink(s, w1, 500.0, 2.0);
            auto lwb = net.AddLink(w1, w2, 30.0, 4.0, "fifo", 50);
            auto lw2 = net.AddLink(w2, d, 500.0, 2.0);
            auto lg0 = net.AddLink(s, g1, 500.0, 15.0);
            auto lgb = net.AddLink(g1, g2, 25.0, 10.0, "fifo", 120);
            auto lg2 = net.AddLink(g2, d, 500.0, 15.0);
            ScheduleRlcAmStalls(lgb.dev_u, 25.0, sim_s, 4.0, 18.0, 42.0, rng);

            auto cw0 = net.AddLink(c_s0, w1, 500.0, 2.0);
            auto cw2 = net.AddLink(w2, c_d0, 500.0, 2.0);
            auto cg0 = net.AddLink(c_s1, g1, 500.0, 15.0);
            auto cg2 = net.AddLink(g2, c_d1, 500.0, 15.0);

            eps[0] = net.RegisterScionPath(s, d, 0, {s, w1, w2, d}, {lw0, lwb, lw2});
            eps[1] = net.RegisterScionPath(s, d, 1, {s, g1, g2, d}, {lg0, lgb, lg2});
            ScionPathInfo sp0; sp0.path_id = 0; sp0.dst_as = 201; sp0.local_iface_id = 1;
            sp0.dir_edges = {{101, 1, 110, 1}, {110, 2, 201, 1}};
            ScionPathInfo sp1; sp1.path_id = 1; sp1.dst_as = 201; sp1.local_iface_id = 2;
            sp1.dir_edges = {{102, 1, 120, 1}, {120, 2, 201, 2}};
            sps = {sp0, sp1};

            comps.push_back(net.AddTcpFlow(c_s0, c_d0, {c_s0, w1, w2, c_d0}, {cw0, lwb, cw2}, "TcpCubic", 5001, SeedUniform(rng, 0.05, 0.3), sim_s, meas_s, false));
            comps.push_back(net.AddTcpFlow(c_s1, c_d1, {c_s1, g1, g2, c_d1}, {cg0, lgb, cg2}, "TcpCubic", 5002, SeedUniform(rng, 0.05, 0.3), sim_s, meas_s, false));

            if (IsNativeTcpAlgo(algo)) {
                auto tf = net.AddTcpFlow(s, d, {s, w1, w2, d}, {lw0, lwb, lw2}, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false);
                Simulator::Stop(Seconds(sim_s + 0.5));
                Simulator::Run();
                out["goodput_mbps"] = tf->GetGoodputMbps();
                Simulator::Destroy();
                PrintJsonMetrics("T2-4", subcase, algo, seed, out);
                return;
            }
            auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
            Simulator::Stop(Seconds(sim_s + 0.5));
            Simulator::Run();
            FillBasicSapexMetrics(out, h, sim_s - meas_s);
            double cg = comps[0]->GetGoodputMbps() + comps[1]->GetGoodputMbps();
            out["comp_mbps"] = cg;
            out["share_pct"] = (out["goodput_mbps"] + cg > 0.01) ? (100.0 * out["goodput_mbps"] / (out["goodput_mbps"] + cg)) : 0.0;
            out["false_pos"] = (out["sbd_confirmed"] > 0.5) ? 1.0 : 0.0;
            out["eligible_disjoint_opp"] = 1.0;
            Simulator::Destroy();
            PrintJsonMetrics("T2-4", subcase, algo, seed, out);
            return;
        } else {
            // CE-10 Counterexample: Tier-A Dual-NIC Wi-Fi (100M, 6ms) + 4G/5G (80M, 38ms + RLC) colliding
            // at shared opaque Destination-AS FIFO (40M, 100p) against equal-weight single-path CUBIC!
            auto w1 = net.CreateNode(), g1 = net.CreateNode(), dc1 = net.CreateNode(), dc2 = net.CreateNode();
            auto lw0 = net.AddLink(s, w1, 100.0, 3.0);
            auto lw1 = net.AddLink(w1, dc1, 100.0, 3.0);
            auto lg0 = net.AddLink(s, g1, 80.0, 19.0, "fifo", 200);
            auto lg1 = net.AddLink(g1, dc1, 80.0, 19.0);
            ScheduleRlcAmStalls(lg0.dev_u, 80.0, sim_s, 4.0, 15.0, 38.0, rng);
            auto lbn = net.AddLink(dc1, dc2, 40.0, 2.0, "fifo", 100);
            auto ld = net.AddLink(dc2, d, 500.0, 1.0);
            auto lc0 = net.AddLink(c_s0, dc1, 100.0, 18.0);
            auto lcd = net.AddLink(dc2, c_d0, 500.0, 1.0);

            eps[0] = net.RegisterScionPath(s, d, 0, {s, w1, dc1, dc2, d}, {lw0, lw1, lbn, ld});
            eps[1] = net.RegisterScionPath(s, d, 1, {s, g1, dc1, dc2, d}, {lg0, lg1, lbn, ld});
            ScionPathInfo sp0; sp0.path_id = 0; sp0.dst_as = 201; sp0.local_iface_id = 1;
            sp0.dir_edges = {{101, 1, 110, 1}, {110, 2, 201, 1}};
            ScionPathInfo sp1; sp1.path_id = 1; sp1.dst_as = 201; sp1.local_iface_id = 2;
            sp1.dir_edges = {{102, 1, 120, 1}, {120, 2, 201, 2}};
            sps = {sp0, sp1};

            comps.push_back(net.AddTcpFlow(c_s0, c_d0, {c_s0, dc1, dc2, c_d0}, {lc0, lbn, lcd}, "TcpCubic", 5001, SeedUniform(rng, 0.05, 0.3), sim_s, meas_s, false));
            if (IsNativeTcpAlgo(algo)) {
                auto tf = net.AddTcpFlow(s, d, {s, w1, dc1, dc2, d}, {lw0, lw1, lbn, ld}, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false);
                Simulator::Stop(Seconds(sim_s + 0.5));
                Simulator::Run();
                out["goodput_mbps"] = tf->GetGoodputMbps();
                Simulator::Destroy();
                PrintJsonMetrics("T2-4", subcase, algo, seed, out);
                return;
            }
            auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
            if (ccfg.sbd_algo == SbdAlgo::OracleSbd) {
                h.ctrl->oracle_shared_pairs.insert(PathPairKey(0, 1));
            }
            Simulator::Stop(Seconds(sim_s + 0.5));
            Simulator::Run();
            FillBasicSapexMetrics(out, h, sim_s - meas_s);
            double cg = comps[0]->GetGoodputMbps();
            out["comp_mbps"] = cg;
            out["share_pct"] = (out["goodput_mbps"] + cg > 0.01) ? (100.0 * out["goodput_mbps"] / (out["goodput_mbps"] + cg)) : 0.0;
            out["util_pct"] = 100.0 * (out["goodput_mbps"] + cg) / 40.0;
            Simulator::Destroy();
            PrintJsonMetrics("T2-4", subcase, algo, seed, out);
            return;
        }
    }

    // Disjoint 2x40M multi-hop paths (or 1x100M w/ 25M TBF Policer)
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    int np = (subcase == "tbf_policer" || subcase == "leo_handover" || subcase == "cap_swing") ? 1 : 2;
    std::vector<LinkHandle> dyn_links;
    std::vector<Ptr<Node>> p0_nodes;
    std::vector<LinkHandle> p0_links;

    for (int i = 0; i < np; ++i) {
        auto b1 = net.CreateNode(), c1 = net.CreateNode(), c2 = net.CreateNode(), b2 = net.CreateNode();
        double rate = (subcase == "tbf_policer") ? 100.0 : 40.0;
        double err = (subcase == "iid_3pct") ? 0.03 : ((subcase == "ge_fading") ? 0.008 : ((subcase == "leo_handover") ? 0.01 : 0.0));
        bool burst = (subcase == "ge_fading");
        std::string qk = (subcase == "tbf_policer") ? "tbf_policer" : "fifo";
        double pol_r = (subcase == "tbf_policer") ? 25.0 : 0.0;
        auto l0 = net.AddLink(s, b1, 500.0, 2.0);
        auto l1 = net.AddLink(b1, c1, 500.0, 4.0);
        auto l2 = net.AddLink(c1, c2, rate, 10.0, qk, 160, err, burst, "fifo", 1000, 0.0, pol_r);
        auto l3 = net.AddLink(c2, b2, 500.0, 4.0);
        auto l4 = net.AddLink(b2, d, 500.0, 2.0);
        std::vector<Ptr<Node>> hn = {s, b1, c1, c2, b2, d};
        std::vector<LinkHandle> hl = {l0, l1, l2, l3, l4};
        if (i == 0) { p0_nodes = hn; p0_links = hl; }
        dyn_links.push_back(l2);
        eps[i] = net.RegisterScionPath(s, d, i, hn, hl);
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
        sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                        {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        sps.push_back(sp);
    }

    double ev1 = 4.0 + SeedUniform(rng, -0.25, 0.25);
    double ev2 = 8.0 + SeedUniform(rng, -0.25, 0.25);
    if (subcase == "leo_handover") {
        // Real Starlink-like ±30ms propagation handover + 1% wireless loss!
        Simulator::Schedule(Seconds(ev1), [ch = dyn_links[0].chan]() { ch->SetAttribute("Delay", StringValue("40ms")); });
        Simulator::Schedule(Seconds(ev2), [ch = dyn_links[0].chan]() { ch->SetAttribute("Delay", StringValue("10ms")); });
    } else if (subcase == "cap_swing") {
        // Real capacity swing: 40M -> 10M -> 40M!
        Simulator::Schedule(Seconds(ev1), [dv = dyn_links[0].dev_u]() { dv->SetDataRate(DataRate("10Mbps")); });
        Simulator::Schedule(Seconds(ev2), [dv = dyn_links[0].dev_u]() { dv->SetDataRate(DataRate("40Mbps")); });
    }

    if (IsNativeTcpAlgo(algo)) {
        auto tf = net.AddTcpFlow(s, d, p0_nodes, p0_links, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        out["goodput_mbps"] = tf->GetGoodputMbps();
        Simulator::Destroy();
        PrintJsonMetrics("T2-4", subcase, algo, seed, out);
        return;
    }

    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
    uint64_t b_ev2 = 0, b_end = 0;
    if (subcase == "cap_swing" || subcase == "leo_handover") {
        Simulator::Schedule(Seconds(ev2), [&]() { b_ev2 = h.stats->unique_bytes_rx; });
        Simulator::Schedule(Seconds(sim_s), [&]() { b_end = h.stats->unique_bytes_rx; });
    }
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    if (subcase == "cap_swing" || subcase == "leo_handover") {
        out["rec_mbps"] = (static_cast<double>(b_end - b_ev2) * 8.0) / ((sim_s - ev2) * 1e6);
    }
    Simulator::Destroy();
    PrintJsonMetrics("T2-4", subcase, algo, seed, out);
}

// --- T2-5: Explicit Adversarial SBD Confusion Matrix (>=20 seeds) & Visibility Boundary ---
void RunT2_5(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: tp_src | tp_transit | tp_dst | tp_asym_pre | fp_i3a_sync | fp_uncong_bridge | vis_boundary
    std::mt19937 rng(seed * 2654435761u + 17u);
    double t_start = SeedUniform(rng, 0.05, 0.40);
    double sim_s = 12.0, meas_s = 3.0;
    std::map<std::string, double> out;

    if (subcase == "tp_src" || subcase == "tp_transit" || subcase == "tp_dst" || subcase == "tp_asym_pre") {
        std::string loc = (subcase == "tp_src") ? "src" : ((subcase == "tp_dst") ? "dst" : "transit");
        double asym_pre = (subcase == "tp_asym_pre") ? 28.0 : 0.0;
        // Distinct base OWD per AS location + realistic stochastic internal background cross-traffic
        // so tp_src, tp_transit, and tp_dst are physically distinct (zero identical-topology aliasing!)
        double base_owd = (subcase == "tp_src") ? 16.0 : ((subcase == "tp_dst") ? 22.0 : 18.0);
        OpaqueBottleneckTopo t;
        BuildOpaqueBottleneckTopo(t, 2, loc, 40.0, base_owd, "fifo", 180, base_owd, asym_pre);
        double bg_start = SeedUniform(rng, 0.10, 0.50);
        t.net.AddUdpCrossTraffic(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, 7300, 4.0, 0.15, 0.35, bg_start, sim_s, true);
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["detected"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
        out["confirm_ms"] = h.ctrl->graph.first_sbd_confirm_ms;
        Simulator::Destroy();
        PrintJsonMetrics("T2-5", subcase, algo, seed, out);
        return;
    }

    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;

    if (subcase == "fp_i3a_sync" || subcase == "fp_uncong_bridge") {
        double burst_t0 = SeedUniform(rng, 0.15, 0.55);
        auto acc = (subcase == "fp_uncong_bridge") ? net.CreateNode() : nullptr;
        LinkHandle acc_link;
        if (acc) acc_link = net.AddLink(s, acc, 500.0, 2.0);
        for (int i = 0; i < 2; ++i) {
            auto c1 = net.CreateNode(), c2 = net.CreateNode();
            auto l0 = net.AddLink(acc ? acc : s, c1, 500.0, 6.0);
            auto l1 = net.AddLink(c1, c2, 25.0, 8.0, "fifo", 120);
            auto l2 = net.AddLink(c2, d, 500.0, 6.0);
            std::vector<Ptr<Node>> hn = acc ? std::vector<Ptr<Node>>{s, acc, c1, c2, d} : std::vector<Ptr<Node>>{s, c1, c2, d};
            std::vector<LinkHandle> hl = acc ? std::vector<LinkHandle>{acc_link, l0, l1, l2} : std::vector<LinkHandle>{l0, l1, l2};
            eps[i] = net.RegisterScionPath(s, d, i, hn, hl);
            ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
            if (acc) sp.dir_edges = {{1, 1, 10, 1}, {10, static_cast<uint16_t>(2 + i), static_cast<uint32_t>(20 + i), 1}, {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
            else sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1}, {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
            sps.push_back(sp);

            if (subcase == "fp_i3a_sync") {
                // Synchronized periodic bursts hitting BOTH disjoint bottlenecks at the EXACT same phase!
                auto xs = net.CreateNode(), xd = net.CreateNode();
                auto xl0 = net.AddLink(xs, c1, 500.0, 1.0);
                auto xl1 = net.AddLink(c2, xd, 500.0, 1.0);
                net.AddUdpCrossTraffic(xs, xd, {xs, c1, c2, xd}, {xl0, l1, xl1}, 7000 + i, 18.0, 0.20, 0.25, burst_t0, sim_s, false);
            }
        }
        auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["false_pos"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("T2-5", subcase, algo, seed, out);
        return;
    }

    // vis_boundary: p0 & p1 share an avoidable congested inter-AS edge (30M, 12ms OWD),
    // while p2 is an independent clean corridor with EQUAL 30M capacity but higher 26ms OWD.
    // Initially curated {p0, p1} -> Lock-In detects shared edge -> populates sbl_edges -> re-curates to {p0, p2}!
    ccfg.k_max = 2;
    auto sh_a = net.CreateNode(), sh_b = net.CreateNode();
    auto sh_link = net.AddLink(sh_a, sh_b, 30.0, 6.0, "fifo", 120);
    for (int i = 0; i < 2; ++i) {
        auto b1 = net.CreateNode(), b2 = net.CreateNode();
        auto l0 = net.AddLink(s, sh_a, 500.0, 2.0);
        auto l1 = net.AddLink(sh_b, b1, 500.0, 2.0 + i * 0.5);
        auto l2 = net.AddLink(b1, b2, 500.0, 2.0);
        auto l3 = net.AddLink(b2, d, 500.0, 2.0);
        eps[i] = net.RegisterScionPath(s, d, i, {s, sh_a, sh_b, b1, b2, d}, {l0, sh_link, l1, l2, l3});
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99; sp.static_latency_ms = 12.0 + i;
        sp.dir_edges = {{1, 1, 15, 1}, {15, static_cast<uint16_t>(2 + i), static_cast<uint32_t>(30 + i), 1}, {static_cast<uint32_t>(30 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        sps.push_back(sp);
    }
    auto g1 = net.CreateNode(), g2 = net.CreateNode();
    auto gl0 = net.AddLink(s, g1, 500.0, 8.0);
    auto gl1 = net.AddLink(g1, g2, 30.0, 10.0, "fifo", 150);
    auto gl2 = net.AddLink(g2, d, 500.0, 8.0);
    eps[2] = net.RegisterScionPath(s, d, 2, {s, g1, g2, d}, {gl0, gl1, gl2});
    ScionPathInfo sp2; sp2.path_id = 2; sp2.dst_as = 99; sp2.static_latency_ms = 26.0;
    sp2.dir_edges = {{1, 9, 40, 1}, {40, 2, 99, 9}};
    sps.push_back(sp2);

    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, 15.0, 6.0);
    Simulator::Stop(Seconds(15.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, 9.0);
    uint64_t tot_m = std::max<uint64_t>(1, h.stats->unique_bytes_meas);
    out["p2_share_pct"] = 100.0 * static_cast<double>(h.stats->bytes_by_path_meas[2]) / tot_m;
    Simulator::Destroy();
    PrintJsonMetrics("T2-5", subcase, algo, seed, out);
}

// --- T2-6: Path-Count Scaling N in {1, 3, 5, 500} + Hidden-Gem DAG + Corridor Collapse & Uncork ---
void RunT2_6(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: n3 | n5 | n500_gem | n500_collapse
    std::mt19937 rng(seed * 2654435761u + 17u);
    double t_start = SeedUniform(rng, 0.05, 0.40);
    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    std::map<std::string, double> out;

    int target_n = (subcase == "n3") ? 3 : ((subcase == "n5") ? 5 : 500);
    std::vector<Ptr<Node>> p0_nodes;
    std::vector<LinkHandle> p0_links;
    LinkHandle gem0_link, gem1_link;

    if (target_n <= 5) {
        for (int i = 0; i < target_n; ++i) {
            auto c1 = net.CreateNode(), c2 = net.CreateNode();
            double rate = (i < 2) ? 40.0 : 12.0;
            auto l0 = net.AddLink(s, c1, 500.0, 4.0 + i);
            auto l1 = net.AddLink(c1, c2, rate, 8.0 + SeedUniform(rng, -0.4, 0.4), "fifo", 160);
            auto l2 = net.AddLink(c2, d, 500.0, 4.0);
            std::vector<Ptr<Node>> hn = {s, c1, c2, d};
            std::vector<LinkHandle> hl = {l0, l1, l2};
            if (i == 0) { p0_nodes = hn; p0_links = hl; }
            eps[i] = net.RegisterScionPath(s, d, i, hn, hl);
            ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
            sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                            {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
            sps.push_back(sp);
        }
    } else {
        // Layered 5-stage SCION DAG with 500 distinct inter-AS paths!
        // 2 completely disjoint 50M hidden gem corridors (indices 240 & 480, with MISLEADING high static_latency_ms!)
        // and 498 narrow 8M paths across 4 narrow intermediate layers (4x4x4x8 = 512 combinations -> exact 500 emitted!).
        std::vector<Ptr<Node>> L1(4), L2(4), L3(4), L4(8);
        for (int i = 0; i < 4; ++i) { L1[i] = net.CreateNode(); L2[i] = net.CreateNode(); L3[i] = net.CreateNode(); }
        for (int i = 0; i < 8; ++i) L4[i] = net.CreateNode();

        std::vector<LinkHandle> e_s1(4), e_4d(8);
        std::vector<std::vector<LinkHandle>> e_12(4, std::vector<LinkHandle>(4));
        std::vector<std::vector<LinkHandle>> e_23(4, std::vector<LinkHandle>(4));
        std::vector<std::vector<LinkHandle>> e_34(4, std::vector<LinkHandle>(8));

        for (int i = 0; i < 4; ++i) e_s1[i] = net.AddLink(s, L1[i], 80.0, 3.0);
        for (int i = 0; i < 4; ++i)
            for (int j = 0; j < 4; ++j) e_12[i][j] = net.AddLink(L1[i], L2[j], 8.0, 4.0, "fifo", 60);
        for (int i = 0; i < 4; ++i)
            for (int j = 0; j < 4; ++j) e_23[i][j] = net.AddLink(L2[i], L3[j], 8.0, 4.0, "fifo", 60);
        for (int i = 0; i < 4; ++i)
            for (int j = 0; j < 8; ++j) e_34[i][j] = net.AddLink(L3[i], L4[j], 8.0, 4.0, "fifo", 60);
        for (int i = 0; i < 8; ++i) e_4d[i] = net.AddLink(L4[i], d, 80.0, 3.0);

        // Two completely disjoint 50M hidden gem corridors!
        auto g0a = net.CreateNode(), g0b = net.CreateNode();
        auto g0l0 = net.AddLink(s, g0a, 500.0, 5.0);
        gem0_link = net.AddLink(g0a, g0b, 50.0, 12.0, "fifo", 200);
        auto g0l2 = net.AddLink(g0b, d, 500.0, 5.0);

        auto g1a = net.CreateNode(), g1b = net.CreateNode();
        auto g1l0 = net.AddLink(s, g1a, 500.0, 6.0);
        gem1_link = net.AddLink(g1a, g1b, 50.0, 12.0, "fifo", 200);
        auto g1l2 = net.AddLink(g1b, d, 500.0, 6.0);

        int pid = 0;
        for (int a = 0; a < 4 && pid < 500; ++a) {
            for (int b = 0; b < 4 && pid < 500; ++b) {
                for (int c = 0; c < 4 && pid < 500; ++c) {
                    for (int e = 0; e < 8 && pid < 500; ++e) {
                        if (pid == 240) {
                            eps[pid] = net.RegisterScionPath(s, d, pid, {s, g0a, g0b, d}, {g0l0, gem0_link, g0l2});
                            ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99;
                            sp.static_latency_ms = 45.0;  // MISLEADING StaticInfo!
                            sp.dir_edges = {{1, 90, 900, 1}, {900, 2, 99, 90}};
                            sps.push_back(sp);
                            ++pid;
                            continue;
                        }
                        if (pid == 480) {
                            eps[pid] = net.RegisterScionPath(s, d, pid, {s, g1a, g1b, d}, {g1l0, gem1_link, g1l2});
                            ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99;
                            sp.static_latency_ms = 48.0;  // MISLEADING StaticInfo!
                            sp.dir_edges = {{1, 91, 901, 1}, {901, 2, 99, 91}};
                            sps.push_back(sp);
                            ++pid;
                            continue;
                        }
                        std::vector<Ptr<Node>> hn = {s, L1[a], L2[b], L3[c], L4[e], d};
                        std::vector<LinkHandle> hl = {e_s1[a], e_12[a][b], e_23[b][c], e_34[c][e], e_4d[e]};
                        if (pid == 0) { p0_nodes = hn; p0_links = hl; }
                        eps[pid] = net.RegisterScionPath(s, d, pid, hn, hl);
                        ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99;
                        sp.static_latency_ms = 14.0;  // Misleading low latency!
                        uint32_t as1 = 100 + a, as2 = 200 + b, as3 = 300 + c, as4 = 400 + e;
                        sp.dir_edges = {{1, static_cast<uint16_t>(a + 1), as1, 1},
                                        {as1, static_cast<uint16_t>(b + 1), as2, 1},
                                        {as2, static_cast<uint16_t>(c + 1), as3, 1},
                                        {as3, static_cast<uint16_t>(e + 1), as4, 1},
                                        {as4, 1, 99, static_cast<uint16_t>(e + 1)}};
                        sps.push_back(sp);
                        ++pid;
                    }
                }
            }
        }
    }

    double sim_s = (subcase == "n500_collapse") ? 18.0 : 12.0;
    double meas_s = 4.0;

    double ev1 = 7.0 + SeedUniform(rng, -0.25, 0.25);
    double ev2 = 13.0 + SeedUniform(rng, -0.25, 0.25);
    if (subcase == "n500_collapse") {
        // Primary gem0 collapses 50M -> 4M, then uncorks 4M -> 50M!
        Simulator::Schedule(Seconds(ev1), [dv = gem0_link.dev_u]() { dv->SetDataRate(DataRate("4Mbps")); });
        Simulator::Schedule(Seconds(ev2), [dv = gem0_link.dev_u]() { dv->SetDataRate(DataRate("50Mbps")); });
    }

    if (IsNativeTcpAlgo(algo)) {
        auto tf = net.AddTcpFlow(s, d, p0_nodes, p0_links, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        out["goodput_mbps"] = tf->GetGoodputMbps();
        Simulator::Destroy();
        PrintJsonMetrics("T2-6", subcase, algo, seed, out);
        return;
    }

    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
    if (ccfg.use_oracle_path) {
        if (target_n <= 5) {
            for (int i = 0; i < target_n; ++i) {
                h.ctrl->oracle_path_bw_rtt[i] = {(i < 2) ? 40.0 : 12.0, 2.0 * (16.0 + i)};
            }
        } else {
            for (int i = 0; i < 500; ++i) {
                if (i == 240 || i == 480) h.ctrl->oracle_path_bw_rtt[i] = {50.0, 44.0};
                else h.ctrl->oracle_path_bw_rtt[i] = {8.0, 36.0};
            }
        }
    }
    uint64_t b_ev1 = 0, b_ev2 = 0, b_end = 0;
    if (subcase == "n500_collapse") {
        Simulator::Schedule(Seconds(ev1), [&]() { b_ev1 = h.stats->unique_bytes_rx; });
        Simulator::Schedule(Seconds(ev2), [&]() { b_ev2 = h.stats->unique_bytes_rx; });
        Simulator::Schedule(Seconds(sim_s), [&]() { b_end = h.stats->unique_bytes_rx; });
    }
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    if (target_n >= 500) {
        uint64_t tot_m = std::max<uint64_t>(1, h.stats->unique_bytes_meas);
        uint64_t gem_b = h.stats->bytes_by_path_meas[240] + h.stats->bytes_by_path_meas[480];
        out["gem_share_pct"] = 100.0 * static_cast<double>(gem_b) / tot_m;
    }
    if (subcase == "n500_collapse") {
        out["during_collapse_mbps"] = (static_cast<double>(b_ev2 - b_ev1) * 8.0) / ((ev2 - ev1) * 1e6);
        out["post_uncork_mbps"] = (static_cast<double>(b_end - b_ev2) * 8.0) / ((sim_s - ev2) * 1e6);
    }
    Simulator::Destroy();
    PrintJsonMetrics("T2-6", subcase, algo, seed, out);
}

// --- T2-7: Simultaneous 5-Class Mixed Workload + C2 Media vs CUBIC/BBR + C4 Scavenger + C5 CBR ---
void RunT2_7(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: mixed_c1_c3_c4 | mixed_c1_c3_noc4 | c4_solo | c2_vs_cubic | c2_vs_bbr | c5_eq_cbr | c5_uneq_cbr | c5_cb55
    std::mt19937 rng(seed * 2654435761u + 17u);
    std::map<std::string, double> out;
    double sim_s = 14.0, meas_s = 3.0;

    if (subcase == "mixed_c1_c3_c4" || subcase == "mixed_c1_c3_noc4") {
        // Simultaneous C1 (100 RPCs) + C3 (Bulk) [+ C4 (Scavenger)] sharing an opaque 50M bottleneck!
        bool include_c4 = (subcase == "mixed_c1_c3_c4");
        double t0_c1 = SeedUniform(rng, 0.05, 0.35);
        double t0_c3 = SeedUniform(rng, 0.05, 0.35);
        double t0_c4 = SeedUniform(rng, 0.05, 0.35);
        MultiHopScionNetwork net;
        auto ca = net.CreateNode(), cb = net.CreateNode();
        auto bl = net.AddLink(ca, cb, 50.0, 5.0, "fifo", 200);
        auto mk_pair = [&](int fidx, TrafficClass tc, bool is_rpc, double t0) {
            auto s = net.CreateNode(), d = net.CreateNode();
            auto l0 = net.AddLink(s, ca, 500.0, 7.5);
            auto l1 = net.AddLink(cb, d, 500.0, 7.5);
            std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
            eps[fidx] = net.RegisterScionPath(s, d, fidx, {s, ca, cb, d}, {l0, bl, l1});
            ScionPathInfo sp; sp.path_id = fidx; sp.dst_as = 99;
            sp.dir_edges = {{1, static_cast<uint16_t>(fidx + 1), 20, 1}, {20, 2, 99, 1}};
            auto cf = ccfg; cf.traffic_class = tc; cf.seed = seed * 10 + fidx;
            return InstallSapexFlow(s, d, cf, {sp}, eps, fidx + 1, 9000 + fidx, 9100 + fidx,
                                    t0, sim_s, meas_s, 0, false, 0.0, true, false, 0.0, 60, is_rpc);
        };
        auto c1 = mk_pair(0, TrafficClass::Interactive, true, t0_c1);
        auto c3 = mk_pair(1, TrafficClass::Bulk, false, t0_c3);
        SapexPairHandle c4;
        if (include_c4) c4 = mk_pair(2, TrafficClass::Scavenger, false, t0_c4);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        out["c1_rpcs_done"] = static_cast<double>(c1.stats->rpc_fcts_ms.size());
        out["c1_p50_ms"] = Percentile(c1.stats->rpc_fcts_ms, 50.0);
        out["c1_p99_ms"] = Percentile(c1.stats->rpc_fcts_ms, 99.0);
        out["c3_mbps"] = (static_cast<double>(c3.stats->unique_bytes_meas) * 8.0) / ((sim_s - meas_s) * 1e6);
        out["c4_mbps"] = include_c4 ? ((static_cast<double>(c4.stats->unique_bytes_meas) * 8.0) / ((sim_s - meas_s) * 1e6)) : 0.0;
        out["c4_share_pct"] = include_c4 ? (100.0 * out["c4_mbps"] / std::max(0.1, out["c3_mbps"] + out["c4_mbps"])) : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("T2-7", subcase, algo, seed, out);
        return;
    }

    if (subcase == "c4_solo") {
        double t_start = SeedUniform(rng, 0.05, 0.35);
        double bowd = 20.0 + SeedUniform(rng, -0.5, 0.5);
        OpaqueBottleneckTopo t;
        BuildOpaqueBottleneckTopo(t, 1, "transit", 50.0, bowd, "fifo", 200);
        ccfg.traffic_class = TrafficClass::Scavenger;
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        Simulator::Destroy();
        PrintJsonMetrics("T2-7", subcase, algo, seed, out);
        return;
    }

    if (subcase == "c2_vs_cubic" || subcase == "c2_vs_bbr") {
        // C2 Real-Time Media (12 Mbps, 60ms E2E deadline, 2% wireless access loss) sharing a
        // SINGLE contending 30M CoDel+ECN queue with real TcpCubic or TcpBbr (no fq_codel free isolation!).
        double sapex_start = SeedUniform(rng, 0.05, 0.35);
        double comp_start = SeedUniform(rng, 0.05, 0.35);
        MultiHopScionNetwork net;
        auto s = net.CreateNode(), d = net.CreateNode(), cs = net.CreateNode(), cd = net.CreateNode();
        auto ca = net.CreateNode(), cb = net.CreateNode();
        auto bl = net.AddLink(ca, cb, 30.0, 5.0, "codel_ecn", 200);
        auto l0 = net.AddLink(s, ca, 200.0, 6.0, "fifo", 100, 0.02);  // 2% wireless access loss!
        auto l1 = net.AddLink(cb, d, 200.0, 6.0);
        auto cl0 = net.AddLink(cs, ca, 500.0, 6.0);
        auto cl1 = net.AddLink(cb, cd, 500.0, 6.0);
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = net.RegisterScionPath(s, d, 0, {s, ca, cb, d}, {l0, bl, l1});
        ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 99; sp.dir_edges = {{1, 1, 20, 1}, {20, 2, 99, 2}};
        ccfg.traffic_class = TrafficClass::RealtimeMedia;
        // Real Linux BBRv1 disables ECN negotiation so CoDel drops BBRv1 rather than endlessly marking ignored CE
        bool comp_ecn = (subcase != "c2_vs_bbr");
        auto comp = net.AddTcpFlow(cs, cd, {cs, ca, cb, cd}, {cl0, bl, cl1},
                                   subcase == "c2_vs_bbr" ? "TcpBbr" : "TcpCubic", 5001, comp_start, sim_s, meas_s, comp_ecn);
        auto h = InstallSapexFlow(s, d, ccfg, {sp}, eps, 1, 9000, 9100, sapex_start, sim_s, meas_s, 0,
                                  false, 0.0, true, true, 12.0, 60, false);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        uint64_t tot_f = std::max<uint64_t>(1, h.stats->frames_created);
        out["ontime_pct"] = 100.0 * static_cast<double>(h.stats->frames_on_time) / tot_f;
        out["miss_pct"] = 100.0 * static_cast<double>(tot_f - h.stats->frames_on_time) / tot_f;
        out["comp_mbps"] = comp->GetGoodputMbps();
        Simulator::Destroy();
        PrintJsonMetrics("T2-7", subcase, algo, seed, out);
        return;
    }

    // c5_eq_cbr | c5_uneq_cbr | c5_cb55: 2 heterogeneous-delay disjoint paths (10ms vs 35ms OWD, 20M each = 40M cap)
    double t_start = SeedUniform(rng, 0.05, 0.35);
    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    for (int i = 0; i < 2; ++i) {
        auto c1 = net.CreateNode(), c2 = net.CreateNode();
        double owd = ((i == 0) ? 10.0 : 35.0) + SeedUniform(rng, -0.5, 0.5);
        auto l0 = net.AddLink(s, c1, 500.0, 2.0);
        auto l1 = net.AddLink(c1, c2, 20.0, owd - 4.0, "fifo", 60);
        auto l2 = net.AddLink(c2, d, 500.0, 2.0);
        eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
        sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                        {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        sps.push_back(sp);
    }
    ccfg.traffic_class = TrafficClass::ConstantRate;
    double rate = (subcase == "c5_cb55") ? 55.0 : 28.0;
    bool eq = (subcase != "c5_uneq_cbr");
    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s, 0, true, rate, eq);
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    out["reorder_pct"] = (h.stats->cbr_delivered > 0) ? (100.0 * static_cast<double>(h.stats->cbr_reordered) / h.stats->cbr_delivered) : 0.0;
    out["max_reorder_depth"] = static_cast<double>(h.stats->cbr_max_reorder_depth);
    out["cb_scale"] = h.ctrl->cb_scale;
    Simulator::Destroy();
    PrintJsonMetrics("T2-7", subcase, algo, seed, out);
}

// --- T2-8: Paired Full (RxTS+ECN+Coop) vs Unilateral RTT-Only ---
void RunT2_8(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: full_clean | rttonly_clean | full_wire1 | rttonly_wire1 | full_revstorm | rttonly_revstorm | full_vscubic | rttonly_vscubic | full_i3a | rttonly_i3a
    std::mt19937 rng(seed * 2654435761u + 17u);
    double sapex_start = SeedUniform(rng, 0.05, 0.40);
    double comp_start = SeedUniform(rng, 0.05, 0.40);
    double burst_t0 = SeedUniform(rng, 0.15, 0.50);

    bool is_tier_case = (subcase.rfind("tier", 0) == 0);
    std::string mode = "clean";
    if (!is_tier_case) {
        bool unilateral = (subcase.rfind("rttonly_", 0) == 0);
        ccfg.allow_rx_ts = !unilateral;
        ccfg.allow_ecn = !unilateral;
        ccfg.allow_peer_coop = !unilateral;
        mode = subcase.substr(subcase.find('_') + 1);
    } else {
        // Respect CLI --rx_ts, --ecn, --coop flags on unified multi-signal tier ladder (CoDel-ECN + reverse ACK storm)!
        mode = "tier_unified";
    }
    double sim_s = 14.0, meas_s = 3.0;
    std::map<std::string, double> out;

    if (mode == "vscubic") {
        OpaqueBottleneckTopo t;
        BuildOpaqueBottleneckTopo(t, 2, "transit", 50.0, 20.0, "fifo", 220);
        auto comp = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, "TcpCubic", 5001, comp_start, sim_s, meas_s, false);
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, sapex_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        double pg = out["goodput_mbps"], cg = comp->GetGoodputMbps();
        out["comp_mbps"] = cg;
        out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("T2-8", subcase, algo, seed, out);
        return;
    }

    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    int np_t8 = (mode == "tier_unified") ? 4 : 2;
    if (mode == "tier_unified") ccfg.k_max = 2;
    for (int i = 0; i < np_t8; ++i) {
        auto c1 = net.CreateNode(), c2 = net.CreateNode();
        double fwd_err = (mode == "wire1") ? 0.01 : 0.0;
        double rev_err = ((mode == "revstorm" || mode == "tier_unified") && i == 0) ? 0.05 : 0.0;
        double cap = (mode == "i3a") ? 25.0 : ((mode == "tier_unified") ? ((i < 2) ? 12.0 : 50.0) : 40.0);
        double owd_i = (mode == "tier_unified") ? ((i < 2) ? (10.0 + i) : (15.0 + i)) : 10.0;
        std::string qk = (mode == "tier_unified") ? "codel_ecn" : "fifo";
        auto l0 = net.AddLink(s, c1, 500.0, 4.0);
        auto l1 = net.AddLink(c1, c2, cap, owd_i + SeedUniform(rng, -0.4, 0.4), qk, 150, fwd_err, false, "fifo", 100, rev_err);
        auto l2 = net.AddLink(c2, d, 500.0, 4.0);
        eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
        sp.static_latency_ms = 2.0 * (8.0 + owd_i);
        sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                        {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        sps.push_back(sp);

        if ((mode == "revstorm" || mode == "tier_unified") && i == 0) {
            // Heavy reverse-path cross-traffic congesting ACK return on path 0!
            auto xs = net.CreateNode(), xd = net.CreateNode();
            auto xl0 = net.AddLink(xs, c2, 500.0, 1.0);
            auto xl1 = net.AddLink(c1, xd, 500.0, 1.0);
            net.AddUdpCrossTraffic(xs, xd, {xs, c2, c1, xd}, {xl0, l1, xl1}, 7100, 42.0, 12.0, 0.01, burst_t0, sim_s, false);
        }
        if (mode == "i3a") {
            auto xs = net.CreateNode(), xd = net.CreateNode();
            auto xl0 = net.AddLink(xs, c1, 500.0, 1.0);
            auto xl1 = net.AddLink(c2, xd, 500.0, 1.0);
            net.AddUdpCrossTraffic(xs, xd, {xs, c1, c2, xd}, {xl0, l1, xl1}, 7200 + i, 18.0, 0.20, 0.25, burst_t0, sim_s, false);
        }
    }
    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, sapex_start, sim_s, meas_s);
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    out["false_pos"] = (mode == "i3a" && h.ctrl->graph.lockin_confirmed_pairs > 0) ? 1.0 : 0.0;
    Simulator::Destroy();
    PrintJsonMetrics("T2-8", subcase, algo, seed, out);
}

// --- T2-9: Zero-Trust Failure Suite (0%-SCMP Single/Double Cut, Forged SCMP Flood, Expiry) ---
void RunT2_9(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: single_cut | double_cut | spoof_flood | path_expiry
    std::mt19937 rng(seed * 2654435761u + 17u);
    double t_start = SeedUniform(rng, 0.05, 0.35);
    double cut_t = 4.0 + SeedUniform(rng, -0.25, 0.25);

    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    std::vector<LinkHandle> b_links;
    for (int i = 0; i < 3; ++i) {
        auto c1 = net.CreateNode(), c2 = net.CreateNode();
        auto l0 = net.AddLink(s, c1, 500.0, 4.0);
        auto l1 = net.AddLink(c1, c2, 40.0, 10.0 + i * 2.0, "fifo", 160);
        auto l2 = net.AddLink(c2, d, 500.0, 4.0);
        b_links.push_back(l1);
        eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
        sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                        {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        if (subcase == "path_expiry" && i == 0) sp.expiry_ms = (cut_t + 1.0) * 1000.0;
        sps.push_back(sp);
    }

    double sim_s = 12.0, meas_s = 2.0;
    ccfg.enable_scmp = false;  // Zero-trust default!
    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);

    auto cut_link = [&](LinkHandle lh) {
        Ptr<RateErrorModel> em = CreateObject<RateErrorModel>();
        em->SetAttribute("ErrorUnit", EnumValue(RateErrorModel::ERROR_UNIT_PACKET));
        em->SetAttribute("ErrorRate", DoubleValue(1.0));
        lh.dev_v->SetReceiveErrorModel(em);
    };

    if (subcase == "single_cut") {
        Simulator::Schedule(Seconds(cut_t), [&, l = b_links[0]]() { cut_link(l); });
    } else if (subcase == "double_cut") {
        Simulator::Schedule(Seconds(cut_t), [&, l0 = b_links[0], l1 = b_links[1]]() { cut_link(l0); cut_link(l1); });
    } else if (subcase == "spoof_flood") {
        // 100 forged SCMP interface-down messages/sec targeting ALL active edges!
        for (int k = 0; k < 200; ++k) {
            Simulator::Schedule(Seconds(2.0 + 0.04 * k), [sender = h.sender, k]() {
                ScionEdge fake{1, static_cast<uint16_t>(1 + (k % 3)), static_cast<uint32_t>(20 + (k % 3)), 1};
                sender->InjectForgedScmp(UndirectedEdge(fake));
            });
        }
    }

    uint64_t b_cut = 0, b_end = 0;
    Simulator::Schedule(Seconds(cut_t), [&]() { b_cut = h.stats->unique_bytes_rx; });
    Simulator::Schedule(Seconds(sim_s), [&]() { b_end = h.stats->unique_bytes_rx; });

    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    std::map<std::string, double> out;
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    out["post_event_mbps"] = (static_cast<double>(b_end - b_cut) * 8.0) / ((sim_s - cut_t) * 1e6);
    out["failover_delay_ms"] = (h.stats->first_failover_ms >= cut_t * 1000.0) ? (h.stats->first_failover_ms - cut_t * 1000.0) : -1.0;
    out["expiry_drops"] = static_cast<double>(h.stats->expiry_drops);
    Simulator::Destroy();
    PrintJsonMetrics("T2-9", subcase, algo, seed, out);
}

// --- T2-10: Rate Scale-Invariance (5M / 50M / 200M / 1G) + Tight W_rx (128 / 256) @ 10:1 RTT Skew ---
void RunT2_10(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: rate_5m | rate_50m | rate_200m | rate_1g | rate_1g_wire1 | wrx_128_skew10 | wrx_256_skew10
    std::mt19937 rng(seed * 2654435761u + 17u);
    double t_start = SeedUniform(rng, 0.05, 0.35);
    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::map<std::string, double> out;

    if (subcase == "wrx_128_skew10" || subcase == "wrx_256_skew10") {
        uint32_t wrx = (subcase == "wrx_128_skew10") ? 128 : 256;
        // Path 0: 40M, 10ms OWD (20ms RTT); Path 1: 40M, 100ms OWD (200ms RTT -> 10:1 skew!)
        std::vector<ScionPathInfo> sps;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        std::vector<Ptr<Node>> p0n;
        std::vector<LinkHandle> p0l;
        for (int i = 0; i < 2; ++i) {
            auto c1 = net.CreateNode(), c2 = net.CreateNode();
            double owd = ((i == 0) ? 10.0 : 100.0) + SeedUniform(rng, -0.4, 0.4);
            auto l0 = net.AddLink(s, c1, 500.0, 2.0);
            auto l1 = net.AddLink(c1, c2, 40.0, owd - 4.0, "fifo", 200);
            auto l2 = net.AddLink(c2, d, 500.0, 2.0);
            if (i == 0) { p0n = {s, c1, c2, d}; p0l = {l0, l1, l2}; }
            eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
            ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
            sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                            {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
            sps.push_back(sp);
        }
        double sim_s = 12.0, meas_s = 2.0;
        if (IsNativeTcpAlgo(algo)) {
            auto tf = net.AddTcpFlow(s, d, p0n, p0l, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false, wrx * 1400);
            Simulator::Stop(Seconds(sim_s + 0.5));
            Simulator::Run();
            out["goodput_mbps"] = tf->GetGoodputMbps();
            Simulator::Destroy();
            PrintJsonMetrics("T2-10", subcase, algo, seed, out);
            return;
        }
        auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s, wrx);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        Simulator::Destroy();
        PrintJsonMetrics("T2-10", subcase, algo, seed, out);
        return;
    }

    // Scale-invariance: 5M, 50M, 200M, 1 Gbps (clean & 1% wireless)!
    double rate = 50.0, err = 0.0;
    double sim_s = 8.0, meas_s = 2.0;
    uint32_t qp = 200;
    if (subcase == "rate_5m") { rate = 5.0; qp = 40; }
    else if (subcase == "rate_50m") { rate = 50.0; qp = 200; }
    else if (subcase == "rate_200m") { rate = 200.0; qp = 600; sim_s = 5.0; meas_s = 1.5; }
    else if (subcase == "rate_1g") { rate = 1000.0; qp = 2500; sim_s = 3.0; meas_s = 1.0; }
    else if (subcase == "rate_1g_wire1") { rate = 1000.0; err = 0.01; qp = 2500; sim_s = 3.0; meas_s = 1.0; }

    auto c1 = net.CreateNode(), c2 = net.CreateNode();
    auto l0 = net.AddLink(s, c1, std::max(500.0, 2.0 * rate), 3.0);
    auto l1 = net.AddLink(c1, c2, rate, 10.0 + SeedUniform(rng, -0.5, 0.5), "fifo", qp, err);
    auto l2 = net.AddLink(c2, d, std::max(500.0, 2.0 * rate), 3.0);
    std::vector<Ptr<Node>> hn = {s, c1, c2, d};
    std::vector<LinkHandle> hl = {l0, l1, l2};

    if (IsNativeTcpAlgo(algo)) {
        auto tf = net.AddTcpFlow(s, d, hn, hl, algo == "sp_bbr" ? "TcpBbr" : "TcpCubic", 5000, t_start, sim_s, meas_s, false);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        out["goodput_mbps"] = tf->GetGoodputMbps();
        out["util_pct"] = 100.0 * out["goodput_mbps"] / rate;
        Simulator::Destroy();
        PrintJsonMetrics("T2-10", subcase, algo, seed, out);
        return;
    }

    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    eps[0] = net.RegisterScionPath(s, d, 0, hn, hl);
    ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 99; sp.dir_edges = {{1, 1, 20, 1}, {20, 2, 99, 2}};
    auto h = InstallSapexFlow(s, d, ccfg, {sp}, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    out["util_pct"] = 100.0 * out["goodput_mbps"] / rate;
    Simulator::Destroy();
    PrintJsonMetrics("T2-10", subcase, algo, seed, out);
}

// --- T2-SNR: Lock-In Matched-Filter SNR & Competing-RTT Dominance Frontier ---
void RunT2_SNR(const std::string& subcase, const std::string& algo, uint32_t seed,
               ControllerConfig ccfg, double snr_rtt_ratio, double snr_bg_frac) {
    std::mt19937 rng(seed * 2654435761u + 23u);
    double t_start = SeedUniform(rng, 0.05, 0.35);
    double comp_start = SeedUniform(rng, 0.10, 0.45);
    double sim_s = 14.0, meas_s = 3.0;
    std::map<std::string, double> out;

    if (subcase == "shared_tcp_rtt" || subcase == "shared_bg_frac") {
        double base_owd = (subcase == "shared_tcp_rtt") ? 24.0 : 18.0;
        double comp_owd = (subcase == "shared_tcp_rtt") ? std::max(3.0, base_owd / std::max(0.5, snr_rtt_ratio)) : base_owd;
        OpaqueBottleneckTopo t;
        double b_del_ov = (subcase == "shared_tcp_rtt") ? 2.0 : -1.0;
        BuildOpaqueBottleneckTopo(t, 2, "transit", 40.0, base_owd, "fifo", 180, comp_owd, 0.0, b_del_ov);
        std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle> comp_tcp;
        if (subcase == "shared_tcp_rtt") {
            comp_tcp = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links,
                                        "TcpCubic", 5000, comp_start, sim_s, meas_s, false);
        } else if (snr_bg_frac > 0.001) {
            double bg_mbps = 40.0 * std::min(0.95, std::max(0.0, snr_bg_frac));
            // Bursty ON/OFF unmodulated cross-traffic on the shared opaque bottleneck
            t.net.AddUdpCrossTraffic(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links,
                                     7400, bg_mbps, 0.18, 0.06, comp_start, sim_s, true);
        }
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["detected"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
        out["confirm_ms"] = h.ctrl->graph.first_sbd_confirm_ms;
        out["lockin_epochs"] = static_cast<double>(h.ctrl->graph.lockin_epochs_run);
        out["snr_rtt_ratio"] = snr_rtt_ratio;
        out["snr_bg_frac"] = snr_bg_frac;
        if (comp_tcp) {
            double cg = comp_tcp->GetGoodputMbps();
            double sg = out["goodput_mbps"];
            out["comp_goodput_mbps"] = cg;
            out["sapex_share"] = (sg + cg > 0.01) ? (sg / (sg + cg)) : 0.0;
        } else {
            out["sapex_share"] = std::min(1.0, out["goodput_mbps"] / 40.0);
        }
        Simulator::Destroy();
        PrintJsonMetrics("T2-SNR", subcase, algo, seed, out);
        return;
    }

    // disjoint_bg_frac: 2 independent 40M bottlenecks hit by phase-synchronized bursty UDP cross-traffic
    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    double burst_t0 = SeedUniform(rng, 0.30, 0.70);
    double bg_mbps = 40.0 * std::min(0.95, std::max(0.0, snr_bg_frac));
    for (int i = 0; i < 2; ++i) {
        auto c1 = net.CreateNode(), c2 = net.CreateNode();
        auto l0 = net.AddLink(s, c1, 500.0, 5.0);
        auto l1 = net.AddLink(c1, c2, 40.0, 8.0, "fifo", 180);
        auto l2 = net.AddLink(c2, d, 500.0, 5.0);
        eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
        sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                        {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        sps.push_back(sp);
        if (bg_mbps > 0.1) {
            auto xs = net.CreateNode(), xd = net.CreateNode();
            auto xl0 = net.AddLink(xs, c1, 500.0, 1.0);
            auto xl1 = net.AddLink(c2, xd, 500.0, 1.0);
            net.AddUdpCrossTraffic(xs, xd, {xs, c1, c2, xd}, {xl0, l1, xl1},
                                   7500 + i, bg_mbps, 0.18, 0.06, burst_t0, sim_s, false);
        }
    }
    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    out["false_pos"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
    out["lockin_epochs"] = static_cast<double>(h.ctrl->graph.lockin_epochs_run);
    out["snr_bg_frac"] = snr_bg_frac;
    Simulator::Destroy();
    PrintJsonMetrics("T2-SNR", subcase, algo, seed, out);
}

// --- S-SCALE: Multi-Flow Scale Sweep M in {1, 6, 10, 50, 100} (Closes M5 & M6!) ---
void RunScaleSuite(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: m1_cubic | m6_cubic | m10_cubic | m50_cubic | m100_cubic | m6_bbr | m10_bbr | m10_mixed | m50_mixed
    std::mt19937 rng(seed * 2654435761u + 31u);
    int n_each = 1;
    std::string comp_mode = "cubic";
    if (subcase.rfind("m1_", 0) == 0) n_each = 1;
    else if (subcase.rfind("m6_", 0) == 0) n_each = 3;
    else if (subcase.rfind("m10_", 0) == 0) n_each = 5;
    else if (subcase.rfind("m50_", 0) == 0) n_each = 25;
    else if (subcase.rfind("m100_", 0) == 0) n_each = 50;
    if (subcase.find("_bbr") != std::string::npos) comp_mode = "bbr";
    else if (subcase.find("_mixed") != std::string::npos) comp_mode = "mixed";

    double rate = std::max(50.0, 12.0 * static_cast<double>(2 * n_each));
    uint32_t qp = static_cast<uint32_t>(std::max(150.0, 22.0 * static_cast<double>(2 * n_each)));
    double sim_s = (n_each >= 25) ? 14.0 : 18.0;
    double meas_s = (n_each >= 25) ? 4.0 : 5.0;

    MultiHopScionNetwork net;
    auto ca = net.CreateNode(), cb = net.CreateNode();
    auto bl = net.AddLink(ca, cb, rate, 5.0, "fifo", qp);

    std::vector<SapexPairHandle> sapex_flows;
    std::vector<std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle>> tcp_flows;

    for (int f = 0; f < n_each; ++f) {
        double s_t0 = SeedUniform(rng, 0.05, 1.20);
        double c_t0 = SeedUniform(rng, 0.05, 1.20);
        auto s = net.CreateNode(), d = net.CreateNode();
        std::vector<ScionPathInfo> sps;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        double acc_rate = std::max(500.0, 2.0 * rate);
        for (int p = 0; p < 2; ++p) {
            auto b1 = net.CreateNode(), b2 = net.CreateNode();
            auto l0 = net.AddLink(s, b1, acc_rate, 6.0);
            auto l1 = net.AddLink(b1, ca, acc_rate, 1.5);
            auto l2 = net.AddLink(cb, b2, acc_rate, 1.5);
            auto l3 = net.AddLink(b2, d, acc_rate, 6.0);
            int pid = f * 2 + p;
            eps[pid] = net.RegisterScionPath(s, d, pid, {s, b1, ca, cb, b2, d}, {l0, l1, bl, l2, l3});
            ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99;
            sp.dir_edges = {{1, static_cast<uint16_t>(10 + p), 20, static_cast<uint16_t>(10 + p)},
                            {20, static_cast<uint16_t>(20 + p), 99, static_cast<uint16_t>(20 + p)}};
            sps.push_back(sp);
        }
        auto cf = ccfg;
        cf.seed = seed * 1000u + static_cast<uint32_t>(f);
        auto hf = InstallSapexFlow(s, d, cf, sps, eps, f + 1, 9000 + f, 12000 + f, s_t0, sim_s, meas_s);
        if (cf.sbd_algo == SbdAlgo::OracleSbd) {
            hf.ctrl->oracle_shared_pairs.insert(PathPairKey(f * 2, f * 2 + 1));
        }
        sapex_flows.push_back(std::move(hf));

        auto cs = net.CreateNode(), cd = net.CreateNode();
        auto cl0 = net.AddLink(cs, ca, acc_rate, 7.5);
        auto cl1 = net.AddLink(cb, cd, acc_rate, 7.5);
        std::string tcp_cc = (comp_mode == "bbr") ? "TcpBbr" : ((comp_mode == "mixed" && (f % 2 == 1)) ? "TcpBbr" : "TcpCubic");
        tcp_flows.push_back(net.AddTcpFlow(cs, cd, {cs, ca, cb, cd}, {cl0, bl, cl1}, tcp_cc, 5100 + f, c_t0, sim_s, meas_s, false));
    }

    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    double s_tot = 0.0, c_tot = 0.0;
    int sbd_act = 0, sbd_pas = 0, sbd_ex = 0;
    uint64_t sum_data_b = 0, sum_shadow_b = 0;
    std::vector<double> all_rates, all_tick_us, all_ack_ns;
    double sum_mem_kb = 0.0;
    for (const auto& h : sapex_flows) {
        double g = (static_cast<double>(h.stats->unique_bytes_meas) * 8.0) / ((sim_s - meas_s) * 1e6);
        s_tot += g;
        all_rates.push_back(g);
        sbd_act += h.ctrl->graph.lockin_confirmed_pairs;
        sbd_pas += h.ctrl->graph.passive_confirmed_pairs;
        sbd_ex += h.ctrl->graph.exonerated_disjoint_pairs;
        sum_data_b += h.stats->data_bytes_tx;
        sum_shadow_b += h.stats->shadow_bytes_tx;
        sum_mem_kb += static_cast<double>(h.ctrl->EstimateMemoryBytes()) / 1024.0;
        for (double tu : h.stats->tick_us) {
            if (all_tick_us.size() < 20000) all_tick_us.push_back(tu);
        }
        for (double an : h.stats->ack_ns) {
            if (all_ack_ns.size() < 50000) all_ack_ns.push_back(an);
        }
    }
    for (const auto& tf : tcp_flows) {
        double g = tf->GetGoodputMbps();
        c_tot += g;
        all_rates.push_back(g);
    }
    double sx = 0.0, sx2 = 0.0;
    for (double x : all_rates) { sx += x; sx2 += x * x; }
    std::map<std::string, double> out;
    out["m_total"] = static_cast<double>(2 * n_each);
    out["goodput_mbps"] = s_tot;
    out["comp_mbps"] = c_tot;
    out["util_pct"] = 100.0 * (s_tot + c_tot) / rate;
    out["share_pct"] = (s_tot + c_tot > 0.01) ? (100.0 * s_tot / (s_tot + c_tot)) : 0.0;
    out["jain_fairness"] = (sx2 > 1e-9) ? ((sx * sx) / (all_rates.size() * sx2)) : 1.0;
    out["sbd_active_hits"] = static_cast<double>(sbd_act);
    out["sbd_passive_hits"] = static_cast<double>(sbd_pas);
    out["sbd_false_exons"] = static_cast<double>(sbd_ex);
    out["probe_pct"] = (sum_data_b > 0) ? (100.0 * static_cast<double>(sum_shadow_b) / sum_data_b) : 0.0;
    out["tick_us_mean"] = all_tick_us.empty() ? 0.0 : (std::accumulate(all_tick_us.begin(), all_tick_us.end(), 0.0) / all_tick_us.size());
    out["tick_us_p95"] = Percentile(all_tick_us, 95.0);
    out["ack_ns_mean"] = all_ack_ns.empty() ? 0.0 : (std::accumulate(all_ack_ns.begin(), all_ack_ns.end(), 0.0) / all_ack_ns.size());
    out["ack_ns_p95"] = Percentile(all_ack_ns, 95.0);
    out["mem_kb"] = sapex_flows.empty() ? 0.0 : (sum_mem_kb / static_cast<double>(sapex_flows.size()));
    Simulator::Destroy();
    PrintJsonMetrics("S-SCALE", subcase, algo, seed, out);
}

// --- S-COMB: Simultaneous Combined Impairments (Closes M8 Precedence Validation!) ---
void RunCombinedImpairments(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: comb_wire_rev_leo | comb_cubic_opaque_m10 | comb_wire_cubic_wrx | comb_policer_cut_expiry | comb_l4s_classic_bbr
    std::mt19937 rng(seed * 2654435761u + 53u);
    double t_start = SeedUniform(rng, 0.05, 0.40);
    std::map<std::string, double> out;
    MultiHopScionNetwork net;

    if (subcase == "comb_wire_rev_leo") {
        // Simultaneous 2% Gilbert-Elliott wireless + heavy reverse ACK bloat + +-30ms LEO handover!
        double sim_s = 16.0, meas_s = 3.0;
        auto s = net.CreateNode(), d = net.CreateNode();
        auto c1 = net.CreateNode(), c2 = net.CreateNode();
        auto l0 = net.AddLink(s, c1, 500.0, 5.0);
        auto l1 = net.AddLink(c1, c2, 40.0, 10.0, "fifo", 160, 0.008, true, "fifo", 160, 0.0, 0.0);
        auto l2 = net.AddLink(c2, d, 500.0, 5.0);
        // Reverse-path UDP cross-traffic bloating ACKs on c2 -> c1!
        auto rs = net.CreateNode(), rd = net.CreateNode();
        auto rl0 = net.AddLink(rs, c2, 500.0, 1.0);
        auto rl1 = net.AddLink(c1, rd, 500.0, 1.0);
        net.AddUdpCrossTraffic(rs, rd, {rs, c2, c1, rd}, {rl0, l1, rl1}, 7700, 32.0, 0.30, 0.20, 1.0, sim_s, true);

        Simulator::Schedule(Seconds(5.0), [ch = l1.chan]() { ch->SetAttribute("Delay", StringValue("40ms")); });
        Simulator::Schedule(Seconds(10.0), [ch = l1.chan]() { ch->SetAttribute("Delay", StringValue("10ms")); });

        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = net.RegisterScionPath(s, d, 0, {s, c1, c2, d}, {l0, l1, l2});
        ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 99; sp.dir_edges = {{1, 1, 20, 1}, {20, 2, 99, 1}};
        auto h = InstallSapexFlow(s, d, ccfg, {sp}, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        Simulator::Destroy();
        PrintJsonMetrics("S-COMB", subcase, algo, seed, out);
        return;
    }

    if (subcase == "comb_cubic_opaque_m10") {
        // M=10 mixed SAPEX+CUBIC + opaque intra-AS bottleneck + healthy visible shared inter-AS edge (M2+M5+M6!)
        double sim_s = 16.0, meas_s = 4.0;
        auto vis_a = net.CreateNode(), vis_b = net.CreateNode();
        auto op_a = net.CreateNode(), op_b = net.CreateNode();
        auto healthy_vis = net.AddLink(vis_a, vis_b, 500.0, 2.0, "fifo", 300);  // Healthy visible inter-AS overlap!
        auto opaque_bn = net.AddLink(op_a, op_b, 100.0, 6.0, "fifo", 300);     // Congested opaque intra-AS bottleneck!
        auto clean_a = net.CreateNode(), clean_b = net.CreateNode();
        auto clean_alt = net.AddLink(clean_a, clean_b, 80.0, 8.0, "fifo", 200);

        std::vector<SapexPairHandle> sfs;
        std::vector<std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle>> tfs;
        for (int f = 0; f < 5; ++f) {
            auto s = net.CreateNode(), d = net.CreateNode();
            auto l_sv = net.AddLink(s, vis_a, 500.0, 3.0);
            auto l_vo = net.AddLink(vis_b, op_a, 500.0, 2.0);
            auto l_od = net.AddLink(op_b, d, 500.0, 5.0);
            auto l_vc = net.AddLink(vis_b, clean_a, 500.0, 3.0);
            auto l_cd = net.AddLink(clean_b, d, 500.0, 4.0);
            std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
            // p0 & p1 share BOTH healthy visible edge (1:1->10:1) AND congested opaque bottleneck!
            // p2 shares ONLY the healthy visible edge (1:1->10:1) and uses clean_alt! (Tests M2 exoneration!)
            eps[0] = net.RegisterScionPath(s, d, 0, {s, vis_a, vis_b, op_a, op_b, d}, {l_sv, healthy_vis, l_vo, opaque_bn, l_od});
            eps[1] = net.RegisterScionPath(s, d, 1, {s, vis_a, vis_b, op_a, op_b, d}, {l_sv, healthy_vis, l_vo, opaque_bn, l_od});
            eps[2] = net.RegisterScionPath(s, d, 2, {s, vis_a, vis_b, clean_a, clean_b, d}, {l_sv, healthy_vis, l_vc, clean_alt, l_cd});
            ScionPathInfo p0; p0.path_id = 0; p0.dst_as = 99; p0.dir_edges = {{1, 1, 10, 1}, {10, 2, 20, 1}, {20, 2, 99, 1}};
            ScionPathInfo p1; p1.path_id = 1; p1.dst_as = 99; p1.dir_edges = {{1, 1, 10, 1}, {10, 3, 20, 3}, {20, 4, 99, 2}};
            ScionPathInfo p2; p2.path_id = 2; p2.dst_as = 99; p2.dir_edges = {{1, 1, 10, 1}, {10, 4, 30, 1}, {30, 2, 99, 3}};
            auto cf = ccfg;
            cf.seed = seed * 100 + f;
            cf.k_max = 3;
            sfs.push_back(InstallSapexFlow(s, d, cf, {p0, p1, p2}, eps, f + 1, 9000 + f, 12000 + f, SeedUniform(rng, 0.05, 0.5), sim_s, meas_s));

            auto cs = net.CreateNode(), cd = net.CreateNode();
            auto cl0 = net.AddLink(cs, op_a, 500.0, 7.0);
            auto cl1 = net.AddLink(op_b, cd, 500.0, 7.0);
            tfs.push_back(net.AddTcpFlow(cs, cd, {cs, op_a, op_b, cd}, {cl0, opaque_bn, cl1}, "TcpCubic", 5100 + f, SeedUniform(rng, 0.05, 0.5), sim_s, meas_s, false));
        }
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        double s_tot = 0.0, c_tot = 0.0, p2_tot = 0.0;
        for (const auto& h : sfs) {
            s_tot += (static_cast<double>(h.stats->unique_bytes_meas) * 8.0) / ((sim_s - meas_s) * 1e6);
            p2_tot += (static_cast<double>(h.stats->bytes_by_path_meas[2]) * 8.0) / ((sim_s - meas_s) * 1e6);
        }
        for (const auto& tf : tfs) c_tot += tf->GetGoodputMbps();
        out["goodput_mbps"] = s_tot;
        out["comp_mbps"] = c_tot;
        out["clean_p2_mbps"] = p2_tot;
        out["opaque_share_pct"] = ((s_tot - p2_tot) + c_tot > 0.01) ? (100.0 * std::max(0.0, s_tot - p2_tot) / (std::max(0.0, s_tot - p2_tot) + c_tot)) : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("S-COMB", subcase, algo, seed, out);
        return;
    }

    if (subcase == "comb_wire_cubic_wrx") {
        // Simultaneous 2% wireless on fast path + competing CUBIC on shared slow path + tight W_rx=192 @ 6:1 skew!
        double sim_s = 14.0, meas_s = 3.0;
        auto s = net.CreateNode(), d = net.CreateNode();
        auto f1 = net.CreateNode(), f2 = net.CreateNode();
        auto sl1 = net.CreateNode(), sl2 = net.CreateNode();
        auto fl0 = net.AddLink(s, f1, 500.0, 2.0);
        auto fl1 = net.AddLink(f1, f2, 40.0, 6.0, "fifo", 120, 0.02);
        auto fl2 = net.AddLink(f2, d, 500.0, 2.0);
        auto sl0 = net.AddLink(s, sl1, 500.0, 20.0);
        auto sl_bn = net.AddLink(sl1, sl2, 30.0, 20.0, "fifo", 200);
        auto sl2l = net.AddLink(sl2, d, 500.0, 20.0);

        auto cs = net.CreateNode(), cd = net.CreateNode();
        auto cl0 = net.AddLink(cs, sl1, 500.0, 20.0);
        auto cl1 = net.AddLink(sl2, cd, 500.0, 20.0);
        auto comp = net.AddTcpFlow(cs, cd, {cs, sl1, sl2, cd}, {cl0, sl_bn, cl1}, "TcpCubic", 5001, 0.1, sim_s, meas_s, false);

        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = net.RegisterScionPath(s, d, 0, {s, f1, f2, d}, {fl0, fl1, fl2});
        eps[1] = net.RegisterScionPath(s, d, 1, {s, sl1, sl2, d}, {sl0, sl_bn, sl2l});
        ScionPathInfo p0; p0.path_id = 0; p0.dst_as = 99; p0.dir_edges = {{1, 1, 20, 1}, {20, 2, 99, 1}};
        ScionPathInfo p1; p1.path_id = 1; p1.dst_as = 99; p1.dir_edges = {{1, 2, 21, 1}, {21, 2, 99, 2}};
        auto h = InstallSapexFlow(s, d, ccfg, {p0, p1}, eps, 1, 9000, 9100, t_start, sim_s, meas_s, 192);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["comp_mbps"] = comp->GetGoodputMbps();
        Simulator::Destroy();
        PrintJsonMetrics("S-COMB", subcase, algo, seed, out);
        return;
    }

    if (subcase == "comb_policer_cut_expiry") {
        // Simultaneous 25M TBF policer on p0 + 0%-SCMP silent link cut on p1 @ 4s + SCION path expiry on p0 @ 7s -> fallback to p2!
        double sim_s = 14.0, meas_s = 2.0;
        auto s = net.CreateNode(), d = net.CreateNode();
        std::vector<ScionPathInfo> sps;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        LinkHandle cut_link;
        for (int i = 0; i < 3; ++i) {
            auto c1 = net.CreateNode(), c2 = net.CreateNode();
            std::string qk = (i == 0) ? "tbf_policer" : "fifo";
            double rate = (i == 0) ? 100.0 : 35.0;
            double pol = (i == 0) ? 25.0 : 0.0;
            auto l0 = net.AddLink(s, c1, 500.0, 4.0 + i);
            auto l1 = net.AddLink(c1, c2, rate, 8.0, qk, 160, 0.0, false, "fifo", 1000, 0.0, pol);
            auto l2 = net.AddLink(c2, d, 500.0, 4.0);
            if (i == 1) cut_link = l1;
            eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
            ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
            if (i == 0) sp.expiry_ms = 7500.0;
            sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                            {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
            sps.push_back(sp);
        }
        Simulator::Schedule(Seconds(4.0), [dv = cut_link.dev_v]() {
            Ptr<RateErrorModel> em = CreateObject<RateErrorModel>();
            em->SetAttribute("ErrorUnit", EnumValue(RateErrorModel::ERROR_UNIT_PACKET));
            em->SetAttribute("ErrorRate", DoubleValue(1.0));
            dv->SetReceiveErrorModel(em);
        });
        auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["expiry_drops"] = static_cast<double>(h.stats->expiry_drops);
        out["first_failover_ms"] = h.stats->first_failover_ms;
        Simulator::Destroy();
        PrintJsonMetrics("S-COMB", subcase, algo, seed, out);
        return;
    }

    // comb_l4s_classic_bbr: L4S-enabled flow hitting Classic CoDel + competing BBR + competing CUBIC simultaneously
    double sim_s = 16.0, meas_s = 4.0;
    ccfg.l4s_capable = (algo == "sapex_v4" || algo == "prague_mp");
    ccfg.allow_ecn = true;
    OpaqueBottleneckTopo t;
    BuildOpaqueBottleneckTopo(t, 2, "transit", 60.0, 20.0, "codel_ecn", 250);
    auto comp_c = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, "TcpCubic", 5001, 0.1, sim_s, meas_s, true);
    auto bs = t.net.CreateNode(), bd = t.net.CreateNode();
    auto bl0 = t.net.AddLink(bs, t.bottleneck_link.u, 500.0, 7.5);
    auto bl1 = t.net.AddLink(t.bottleneck_link.v, bd, 500.0, 7.5);
    auto comp_b = t.net.AddTcpFlow(bs, bd, {bs, t.bottleneck_link.u, t.bottleneck_link.v, bd}, {bl0, t.bottleneck_link, bl1}, "TcpBbr", 5002, 0.2, sim_s, meas_s, false);
    auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, t_start, sim_s, meas_s);
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    double pg = out["goodput_mbps"], c1 = comp_c->GetGoodputMbps(), c2 = comp_b->GetGoodputMbps();
    out["cubic_mbps"] = c1;
    out["bbr_mbps"] = c2;
    out["share_pct"] = (pg + c1 + c2 > 0.01) ? (100.0 * pg / (pg + c1 + c2)) : 0.0;
    Simulator::Destroy();
    PrintJsonMetrics("S-COMB", subcase, algo, seed, out);
}

// --- S-SBD-LIFE: Operational Lifetime T=180..300s FWER & M2 Healthy-Overlap+Opaque Localization ---
void RunSbdLifetime(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // subcase: disjoint_300s | disjoint_sync_burst_300s | shared_opaque_120s | healthy_overlap_opaque
    std::mt19937 rng(seed * 2654435761u + 79u);
    double t_start = SeedUniform(rng, 0.05, 0.40);
    std::map<std::string, double> out;
    MultiHopScionNetwork net;

    if (subcase == "healthy_overlap_opaque") {
        // M2 Critical Test: p0 & p1 share a HEALTHY visible edge (1:1->10:1) AND a CONGESTED opaque intra-AS bottleneck (30M),
        // while p2 shares ONLY the HEALTHY visible edge (1:1->10:1) and routes around the opaque bottleneck (45M).
        // Four disjoint-ingress alternatives p3..p6 (26M, 25M, 24.5M, 24M) share (1:9->40:1) so (1:1->10:1) is not a universal
        // bridge, {p0, p3, p1, p2} all enter the K=4 working set, (p0,p1) confirm shared SBD, and ablate=edge_exon evicts p2!
        double sim_s = 22.0, meas_s = 8.0;
        ccfg.k_max = 4;
        auto s = net.CreateNode(), d = net.CreateNode();
        auto va = net.CreateNode(), vb = net.CreateNode();
        auto oa = net.CreateNode(), ob = net.CreateNode();
        auto ca = net.CreateNode(), cb = net.CreateNode();
        auto l_sv = net.AddLink(s, va, 500.0, 2.0);
        auto l_vis = net.AddLink(va, vb, 500.0, 2.0, "fifo", 200);
        auto l_vo = net.AddLink(vb, oa, 500.0, 3.0);
        auto l_op = net.AddLink(oa, ob, 60.0, 8.0, "fifo", 180);
        auto l_od = net.AddLink(ob, d, 500.0, 3.0);
        auto l_vc = net.AddLink(vb, ca, 500.0, 4.0);
        auto l_cl = net.AddLink(ca, cb, 50.0, 10.0, "fifo", 180);
        auto l_cd = net.AddLink(cb, d, 500.0, 4.0);
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = net.RegisterScionPath(s, d, 0, {s, va, vb, oa, ob, d}, {l_sv, l_vis, l_vo, l_op, l_od});
        eps[1] = net.RegisterScionPath(s, d, 1, {s, va, vb, oa, ob, d}, {l_sv, l_vis, l_vo, l_op, l_od});
        eps[2] = net.RegisterScionPath(s, d, 2, {s, va, vb, ca, cb, d}, {l_sv, l_vis, l_vc, l_cl, l_cd});
        ScionPathInfo p0; p0.path_id = 0; p0.dst_as = 99; p0.static_latency_ms = 36.0; p0.dir_edges = {{1, 1, 10, 1}, {10, 2, 20, 1}, {20, 2, 99, 1}};
        ScionPathInfo p1; p1.path_id = 1; p1.dst_as = 99; p1.static_latency_ms = 36.5; p1.dir_edges = {{1, 1, 10, 1}, {10, 3, 20, 2}, {20, 3, 99, 2}};
        ScionPathInfo p2; p2.path_id = 2; p2.dst_as = 99; p2.static_latency_ms = 40.0; p2.dir_edges = {{1, 1, 10, 1}, {10, 4, 30, 1}, {30, 2, 99, 3}};
        std::vector<ScionPathInfo> sps = {p0, p1, p2};
        const double alt_bw[4] = {28.0, 27.0, 26.0, 25.5};
        const double alt_lat[4] = {52.0, 56.0, 58.0, 60.0};
        for (int a = 0; a < 4; ++a) {
            int pid = 3 + a;
            auto ea = net.CreateNode(), eb = net.CreateNode();
            auto la0 = net.AddLink(s, ea, 500.0, 8.0 + a);
            auto la1 = net.AddLink(ea, eb, alt_bw[a], 12.0, "fifo", 120);
            auto la2 = net.AddLink(eb, d, 500.0, 8.0 + a);
            eps[pid] = net.RegisterScionPath(s, d, pid, {s, ea, eb, d}, {la0, la1, la2});
            ScionPathInfo pa; pa.path_id = pid; pa.dst_as = 99; pa.static_latency_ms = alt_lat[a];
            pa.dir_edges = {{1, 9, 40, 1}, {40, static_cast<uint16_t>(2 + a), 99, static_cast<uint16_t>(7 + a)}};
            sps.push_back(pa);
        }
        auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        uint64_t tot_m = std::max<uint64_t>(1, h.stats->unique_bytes_meas);
        out["p2_clean_share_pct"] = 100.0 * static_cast<double>(h.stats->bytes_by_path_meas[2]) / tot_m;
        out["healthy_vis_suspicion"] = h.ctrl->graph.EdgeSuspicionNow({1, 1, 10, 1}, sim_s * 1000.0);
        Simulator::Destroy();
        PrintJsonMetrics("S-SBD-LIFE", subcase, algo, seed, out);
        return;
    }

    bool is_shared = (subcase == "shared_opaque_120s");
    bool is_300ep = (subcase == "disjoint_sync_burst_300ep");
    double sim_s = is_shared ? 120.0 : (is_300ep ? 900.0 : 300.0);
    double meas_s = 5.0;
    if (is_shared) {
        OpaqueBottleneckTopo t;
        BuildOpaqueBottleneckTopo(t, 2, "transit", 40.0, 20.0, "fifo", 180);
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, t_start, sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["lifetime_tp"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
        out["confirm_ms"] = h.ctrl->graph.first_sbd_confirm_ms;
        Simulator::Destroy();
        PrintJsonMetrics("S-SBD-LIFE", subcase, algo, seed, out);
        return;
    }

    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    double burst_t0 = SeedUniform(rng, 0.15, 0.65);
    for (int i = 0; i < 2; ++i) {
        auto c1 = net.CreateNode(), c2 = net.CreateNode();
        auto l0 = net.AddLink(s, c1, 500.0, 6.0 + i * 2.0);
        auto l1 = net.AddLink(c1, c2, 25.0, 8.0, "fifo", 120);
        auto l2 = net.AddLink(c2, d, 500.0, 6.0);
        eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
        ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
        sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                        {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
        sps.push_back(sp);
        if (subcase == "disjoint_sync_burst_300s" || is_300ep) {
            auto xs = net.CreateNode(), xd = net.CreateNode();
            auto xl0 = net.AddLink(xs, c1, 500.0, 1.0);
            auto xl1 = net.AddLink(c2, xd, 500.0, 1.0);
            net.AddUdpCrossTraffic(xs, xd, {xs, c1, c2, xd}, {xl0, l1, xl1}, 7100 + i, 16.0, 0.25, 0.25, burst_t0, sim_s, false);
        }
    }
    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, t_start, sim_s, meas_s);
    if (is_300ep) {
        for (double tc = 15.0; tc < sim_s; tc += 5.0) {
            Simulator::Schedule(Seconds(tc), [h]() {
                if (h.ctrl->graph.lockin_epochs_run >= 300 ||
                    (!h.ctrl->cfg.rk.enable_active_sbd && h.ctrl->graph.passive_evals >= 300)) {
                    Simulator::Stop();
                }
            });
        }
    }
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    double actual_s = std::min(sim_s, Simulator::Now().GetSeconds());
    FillBasicSapexMetrics(out, h, std::max(1.0, actual_s - meas_s));
    out["actual_sim_s"] = actual_s;
    out["lifetime_fp"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
    out["eligible_disjoint_opp"] = (h.ctrl->graph.lockin_epochs_run > 0 || h.ctrl->graph.passive_evals > 0) ? 1.0 : 0.0;
    Simulator::Destroy();
    PrintJsonMetrics("S-SBD-LIFE", subcase, algo, seed, out);
}

// --- S-HELDOUT: Unseen Randomized Multi-AS SCION Topology Generator (Strictly Frozen Post-Manifest!) ---
void RunHeldoutSuite(const std::string& subcase, const std::string& algo, uint32_t seed, uint32_t heldout_seed, ControllerConfig ccfg) {
    // subcase: unseen_rand_opaque | unseen_rand_disjoint | unseen_rand_n500 | unseen_rand_hetero_aqm
    std::mt19937 rng((heldout_seed * 1000003u) ^ (seed * 2654435761u) ^ 0x5bd1e995u);
    std::map<std::string, double> out;
    double sim_s = 15.0, meas_s = 4.0;

    static const char* kAqms[4] = {"fifo", "codel_ecn", "fq_codel", "pie_ecn"};
    std::string qkind = kAqms[rng() % 4];
    bool use_ecn = (qkind != "fifo");
    double rate = SeedUniform(rng, 25.0, 120.0);
    double base_owd = SeedUniform(rng, 10.0, 65.0);
    double bdp_pkts = (rate * 125.0 * 2.0 * base_owd) / 1400.0;
    uint32_t qp = static_cast<uint32_t>(std::clamp(SeedUniform(rng, 0.4, 2.2) * bdp_pkts, 30.0, 800.0));
    const bool orig_allow_ecn = ccfg.allow_ecn;
    ccfg.allow_ecn = orig_allow_ecn && use_ecn;

    if (subcase == "unseen_rand_opaque" || subcase == "unseen_rand_hetero_aqm") {
        const char* locs[3] = {"src", "transit", "dst"};
        std::string loc = locs[rng() % 3];
        double comp_owd = (subcase == "unseen_rand_hetero_aqm") ? SeedUniform(rng, 10.0, 75.0) : base_owd;
        double asym_pre = SeedUniform(rng, 0.0, 25.0);
        int np = 2 + static_cast<int>(rng() % 3);  // 2..4 paths
        OpaqueBottleneckTopo t;
        BuildOpaqueBottleneckTopo(t, np, loc, rate, base_owd, qkind, qp, comp_owd, asym_pre);
        bool vs_bbr = (rng() % 2 == 1);
        auto comp = t.net.AddTcpFlow(t.comp_src, t.comp_dst, t.comp_nodes, t.comp_links, vs_bbr ? "TcpBbr" : "TcpCubic",
                                     5001, SeedUniform(rng, 0.05, 0.5), sim_s, meas_s, vs_bbr ? false : use_ecn);
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, SeedUniform(rng, 0.05, 0.5), sim_s, meas_s);
        if (ccfg.sbd_algo == SbdAlgo::OracleSbd) {
            for (int i = 0; i < np; ++i)
                for (int j = i + 1; j < np; ++j)
                    h.ctrl->oracle_shared_pairs.insert(PathPairKey(i, j));
        }
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        double pg = out["goodput_mbps"], cg = comp->GetGoodputMbps();
        out["comp_mbps"] = cg;
        out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
        out["util_pct"] = 100.0 * (pg + cg) / rate;
        out["true_rate_mbps"] = rate;
        out["is_fq_codel"] = (qkind == "fq_codel") ? 1.0 : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("S-HELDOUT", subcase, algo, seed, out);
        return;
    }

    if (subcase == "unseen_rand_disjoint") {
        MultiHopScionNetwork net;
        auto s = net.CreateNode(), d = net.CreateNode();
        int np = 2 + static_cast<int>(rng() % 3);
        std::vector<ScionPathInfo> sps;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        double sum_cap = 0.0;
        for (int i = 0; i < np; ++i) {
            auto c1 = net.CreateNode(), c2 = net.CreateNode();
            double ri = SeedUniform(rng, 18.0, 65.0);
            double di = SeedUniform(rng, 6.0, 35.0);
            double wi = (rng() % 3 == 0) ? SeedUniform(rng, 0.01, 0.03) : 0.0;
            sum_cap += ri;
            auto l0 = net.AddLink(s, c1, 500.0, 2.0);
            auto l1 = net.AddLink(c1, c2, ri, di, qkind, qp, wi);
            auto l2 = net.AddLink(c2, d, 500.0, 2.0);
            eps[i] = net.RegisterScionPath(s, d, i, {s, c1, c2, d}, {l0, l1, l2});
            ScionPathInfo sp; sp.path_id = i; sp.dst_as = 99;
            sp.dir_edges = {{1, static_cast<uint16_t>(1 + i), static_cast<uint32_t>(20 + i), 1},
                            {static_cast<uint32_t>(20 + i), 2, 99, static_cast<uint16_t>(1 + i)}};
            sps.push_back(sp);
        }
        auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, SeedUniform(rng, 0.05, 0.4), sim_s, meas_s);
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        out["agg_cap_mbps"] = sum_cap;
        out["util_pct"] = 100.0 * out["goodput_mbps"] / std::max(1.0, sum_cap);
        out["false_pos"] = ((h.ctrl->graph.lockin_confirmed_pairs + h.ctrl->graph.passive_confirmed_pairs) > 0) ? 1.0 : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("S-HELDOUT", subcase, algo, seed, out);
        return;
    }

    if (subcase == "unseen_rand_mobile_disjoint" || subcase == "unseen_rand_mobile_dst_bn") {
        // v4.1 Unseen Randomized Dual-NIC Mobile Wi-Fi + 4G/5G RLC-AM Topologies (frozen post-manifest!)
        double m_sim_s = 30.0, m_meas_s = 8.0;
        ccfg.k_max = 2;
        static const char* kMobAqms[3] = {"fifo", "codel_ecn", "fq_codel"};
        std::string mqk = kMobAqms[rng() % 3];
        bool m_ecn = (mqk != "fifo");
        ccfg.allow_ecn = orig_allow_ecn && m_ecn;

        double w_rate = SeedUniform(rng, 22.0, 50.0);
        double c_rate = SeedUniform(rng, 18.0, 42.0);
        double w_owd = SeedUniform(rng, 6.0, 16.0);
        double c_owd = SeedUniform(rng, 12.0, 58.0);
        double rlc_hz = SeedUniform(rng, 2.5, 5.5);
        double rlc_max = SeedUniform(rng, 26.0, 48.0);

        MultiHopScionNetwork net;
        auto s = net.CreateNode(), d = net.CreateNode();
        std::vector<ScionPathInfo> sps;
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        ScionPathInfo sp0; sp0.path_id = 0; sp0.dst_as = 201; sp0.local_iface_id = 1;
        sp0.dir_edges = {{101, 1, 110, 1}, {110, 2, 201, 1}};
        ScionPathInfo sp1; sp1.path_id = 1; sp1.dst_as = 201; sp1.local_iface_id = 2;
        sp1.dir_edges = {{102, 1, 120, 1}, {120, 2, 201, 2}};
        sps = {sp0, sp1};

        if (subcase == "unseen_rand_mobile_disjoint") {
            auto w1 = net.CreateNode(), w2 = net.CreateNode(), g1 = net.CreateNode(), g2 = net.CreateNode();
            auto cs0 = net.CreateNode(), cd0 = net.CreateNode(), cs1 = net.CreateNode(), cd1 = net.CreateNode();
            uint32_t qw = static_cast<uint32_t>(std::clamp(SeedUniform(rng, 0.7, 1.8) * (w_rate * 125.0 * 2.0 * w_owd / 1400.0), 40.0, 240.0));
            uint32_t qc = static_cast<uint32_t>(std::clamp(SeedUniform(rng, 0.7, 1.8) * (c_rate * 125.0 * 2.0 * c_owd / 1400.0), 60.0, 320.0));
            auto lw0 = net.AddLink(s, w1, 500.0, 2.0);
            auto lwb = net.AddLink(w1, w2, w_rate, std::max(2.0, w_owd - 4.0), mqk, qw);
            auto lw2 = net.AddLink(w2, d, 500.0, 2.0);
            auto lg0 = net.AddLink(s, g1, 500.0, 2.0);
            auto lgb = net.AddLink(g1, g2, c_rate, std::max(4.0, c_owd - 4.0), mqk, qc);
            auto lg2 = net.AddLink(g2, d, 500.0, 2.0);
            ScheduleRlcAmStalls(lgb.dev_u, c_rate, m_sim_s, rlc_hz, 15.0, rlc_max, rng);

            auto cw0 = net.AddLink(cs0, w1, 500.0, 2.0), cw2 = net.AddLink(w2, cd0, 500.0, 2.0);
            auto cg0 = net.AddLink(cs1, g1, 500.0, 2.0), cg2 = net.AddLink(g2, cd1, 500.0, 2.0);
            auto f0 = net.AddTcpFlow(cs0, cd0, {cs0, w1, w2, cd0}, {cw0, lwb, cw2}, "TcpCubic", 5001, SeedUniform(rng, 0.05, 0.4), m_sim_s, m_meas_s, m_ecn);
            auto f1 = net.AddTcpFlow(cs1, cd1, {cs1, g1, g2, cd1}, {cg0, lgb, cg2}, "TcpCubic", 5002, SeedUniform(rng, 0.05, 0.4), m_sim_s, m_meas_s, m_ecn);

            eps[0] = net.RegisterScionPath(s, d, 0, {s, w1, w2, d}, {lw0, lwb, lw2});
            eps[1] = net.RegisterScionPath(s, d, 1, {s, g1, g2, d}, {lg0, lgb, lg2});
            auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, SeedUniform(rng, 0.05, 0.4), m_sim_s, m_meas_s);
            Simulator::Stop(Seconds(m_sim_s + 0.5));
            Simulator::Run();
            FillBasicSapexMetrics(out, h, m_sim_s - m_meas_s);
            double cg = f0->GetGoodputMbps() + f1->GetGoodputMbps();
            out["comp_mbps"] = cg;
            out["share_pct"] = (out["goodput_mbps"] + cg > 0.01) ? (100.0 * out["goodput_mbps"] / (out["goodput_mbps"] + cg)) : 0.0;
            out["agg_cap_mbps"] = w_rate + c_rate;
            out["false_pos"] = (out["sbd_confirmed"] > 0.5) ? 1.0 : 0.0;
            out["eligible_disjoint_opp"] = 1.0;
            Simulator::Destroy();
            PrintJsonMetrics("S-HELDOUT", subcase, algo, seed, out);
            return;
        } else {
            double dst_rate = SeedUniform(rng, 30.0, 70.0);
            int m_comp = (rng() % 3 == 0) ? 4 : 1;
            uint32_t qd = static_cast<uint32_t>(std::clamp(SeedUniform(rng, 0.6, 1.8) * (dst_rate * 125.0 * 2.0 * (0.5 * (w_owd + c_owd)) / 1400.0), 50.0, 320.0));
            auto w1 = net.CreateNode(), g1 = net.CreateNode(), dc1 = net.CreateNode(), dc2 = net.CreateNode();
            auto lw0 = net.AddLink(s, w1, 200.0, 0.5 * w_owd);
            auto lw1 = net.AddLink(w1, dc1, 200.0, 0.5 * w_owd);
            auto lg0 = net.AddLink(s, g1, 120.0, 0.5 * c_owd, "fifo", 240);
            auto lg1 = net.AddLink(g1, dc1, 120.0, 0.5 * c_owd);
            ScheduleRlcAmStalls(lg0.dev_u, 120.0, m_sim_s, rlc_hz, 15.0, rlc_max, rng);
            auto lbn = net.AddLink(dc1, dc2, dst_rate, 2.0, mqk, qd);
            auto ld = net.AddLink(dc2, d, 500.0, 1.0);
            eps[0] = net.RegisterScionPath(s, d, 0, {s, w1, dc1, dc2, d}, {lw0, lw1, lbn, ld});
            eps[1] = net.RegisterScionPath(s, d, 1, {s, g1, dc1, dc2, d}, {lg0, lg1, lbn, ld});
            std::vector<std::shared_ptr<MultiHopScionNetwork::TcpFlowHandle>> comps;
            double c_ref_owd = 0.5 * (w_owd + c_owd);
            for (int m = 0; m < m_comp; ++m) {
                auto cs = net.CreateNode(), cd = net.CreateNode();
                auto lc0 = net.AddLink(cs, dc1, 200.0, c_ref_owd);
                auto lcd = net.AddLink(dc2, cd, 500.0, 1.0);
                comps.push_back(net.AddTcpFlow(cs, cd, {cs, dc1, dc2, cd}, {lc0, lbn, lcd}, "TcpCubic",
                                               static_cast<uint16_t>(5100 + m), SeedUniform(rng, 0.05, 0.4), m_sim_s, m_meas_s, m_ecn));
            }
            auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, SeedUniform(rng, 0.05, 0.4), m_sim_s, m_meas_s);
            if (ccfg.sbd_algo == SbdAlgo::OracleSbd) {
                h.ctrl->oracle_shared_pairs.insert(PathPairKey(0, 1));
            }
            Simulator::Stop(Seconds(m_sim_s + 0.5));
            Simulator::Run();
            FillBasicSapexMetrics(out, h, m_sim_s - m_meas_s);
            double cg = 0.0;
            for (const auto& cf : comps) cg += cf->GetGoodputMbps();
            double pg = out["goodput_mbps"];
            out["comp_mbps"] = cg;
            out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
            out["fair_share_pct"] = 100.0 / static_cast<double>(m_comp + 1);
            out["share_ratio"] = (out["fair_share_pct"] > 0.01) ? (out["share_pct"] / out["fair_share_pct"]) : 0.0;
            out["util_pct"] = 100.0 * (pg + cg) / dst_rate;
            out["is_fq_codel"] = (mqk == "fq_codel") ? 1.0 : 0.0;
            Simulator::Destroy();
            PrintJsonMetrics("S-HELDOUT", subcase, algo, seed, out);
            return;
        }
    }

    // unseen_rand_n500: Randomized N=500 catalog with randomly placed hidden gems & varying decoy capacities
    MultiHopScionNetwork net;
    auto s = net.CreateNode(), d = net.CreateNode();
    std::vector<Ptr<Node>> L1(4), L2(4), L3(4), L4(8);
    for (int i = 0; i < 4; ++i) { L1[i] = net.CreateNode(); L2[i] = net.CreateNode(); L3[i] = net.CreateNode(); }
    for (int i = 0; i < 8; ++i) L4[i] = net.CreateNode();
    std::vector<LinkHandle> e_s1(4), e_4d(8);
    std::vector<std::vector<LinkHandle>> e_12(4, std::vector<LinkHandle>(4));
    std::vector<std::vector<LinkHandle>> e_23(4, std::vector<LinkHandle>(4));
    std::vector<std::vector<LinkHandle>> e_34(4, std::vector<LinkHandle>(8));
    double decoy_bw = SeedUniform(rng, 5.0, 12.0);
    double gem_bw = SeedUniform(rng, 45.0, 80.0);
    for (int i = 0; i < 4; ++i) e_s1[i] = net.AddLink(s, L1[i], 100.0, 3.0);
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 4; ++j) e_12[i][j] = net.AddLink(L1[i], L2[j], decoy_bw, 4.0, "fifo", 60);
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 4; ++j) e_23[i][j] = net.AddLink(L2[i], L3[j], decoy_bw, 4.0, "fifo", 60);
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 8; ++j) e_34[i][j] = net.AddLink(L3[i], L4[j], decoy_bw, 4.0, "fifo", 60);
    for (int i = 0; i < 8; ++i) e_4d[i] = net.AddLink(L4[i], d, 100.0, 3.0);

    int gem_idx0 = 50 + static_cast<int>(rng() % 200);
    int gem_idx1 = 260 + static_cast<int>(rng() % 230);
    auto g0a = net.CreateNode(), g0b = net.CreateNode();
    auto g0l0 = net.AddLink(s, g0a, 500.0, 5.0);
    auto g0l1 = net.AddLink(g0a, g0b, gem_bw, SeedUniform(rng, 8.0, 20.0), "fifo", 200);
    auto g0l2 = net.AddLink(g0b, d, 500.0, 5.0);
    auto g1a = net.CreateNode(), g1b = net.CreateNode();
    auto g1l0 = net.AddLink(s, g1a, 500.0, 6.0);
    auto g1l1 = net.AddLink(g1a, g1b, gem_bw, SeedUniform(rng, 8.0, 20.0), "fifo", 200);
    auto g1l2 = net.AddLink(g1b, d, 500.0, 6.0);

    std::vector<ScionPathInfo> sps;
    std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
    int pid = 0;
    for (int a = 0; a < 4 && pid < 500; ++a)
        for (int b = 0; b < 4 && pid < 500; ++b)
            for (int c = 0; c < 4 && pid < 500; ++c)
                for (int e = 0; e < 8 && pid < 500; ++e) {
                    if (pid == gem_idx0) {
                        eps[pid] = net.RegisterScionPath(s, d, pid, {s, g0a, g0b, d}, {g0l0, g0l1, g0l2});
                        ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99; sp.static_latency_ms = 55.0;
                        sp.dir_edges = {{1, 90, 900, 1}, {900, 2, 99, 90}};
                        sps.push_back(sp);
                    } else if (pid == gem_idx1) {
                        eps[pid] = net.RegisterScionPath(s, d, pid, {s, g1a, g1b, d}, {g1l0, g1l1, g1l2});
                        ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99; sp.static_latency_ms = 58.0;
                        sp.dir_edges = {{1, 91, 901, 1}, {901, 2, 99, 91}};
                        sps.push_back(sp);
                    } else {
                        eps[pid] = net.RegisterScionPath(s, d, pid, {s, L1[a], L2[b], L3[c], L4[e], d}, {e_s1[a], e_12[a][b], e_23[b][c], e_34[c][e], e_4d[e]});
                        ScionPathInfo sp; sp.path_id = pid; sp.dst_as = 99; sp.static_latency_ms = 14.0;
                        sp.dir_edges = {{1, static_cast<uint16_t>(a + 1), static_cast<uint32_t>(100 + a), 1},
                                        {static_cast<uint32_t>(100 + a), static_cast<uint16_t>(b + 1), static_cast<uint32_t>(200 + b), 1},
                                        {static_cast<uint32_t>(200 + b), static_cast<uint16_t>(c + 1), static_cast<uint32_t>(300 + c), 1},
                                        {static_cast<uint32_t>(300 + c), static_cast<uint16_t>(e + 1), static_cast<uint32_t>(400 + e), 1},
                                        {static_cast<uint32_t>(400 + e), 1, 99, static_cast<uint16_t>(e + 1)}};
                        sps.push_back(sp);
                    }
                    ++pid;
                }
    auto h = InstallSapexFlow(s, d, ccfg, sps, eps, 1, 9000, 9100, SeedUniform(rng, 0.05, 0.4), sim_s, meas_s);
    if (ccfg.use_oracle_path) {
        for (int i = 0; i < 500; ++i) {
            h.ctrl->oracle_path_bw_rtt[i] = (i == gem_idx0 || i == gem_idx1) ? std::make_pair(gem_bw, 36.0) : std::make_pair(decoy_bw, 36.0);
        }
    }
    Simulator::Stop(Seconds(sim_s + 0.5));
    Simulator::Run();
    FillBasicSapexMetrics(out, h, sim_s - meas_s);
    uint64_t tot_m = std::max<uint64_t>(1, h.stats->unique_bytes_meas);
    out["gem_share_pct"] = 100.0 * static_cast<double>(h.stats->bytes_by_path_meas[gem_idx0] + h.stats->bytes_by_path_meas[gem_idx1]) / tot_m;
    out["oracle_cap_mbps"] = 2.0 * gem_bw;
    Simulator::Destroy();
    PrintJsonMetrics("S-HELDOUT", subcase, algo, seed, out);
}

// --- RECONCILE: Controlled Parameter-Matched ns-3 vs. Linux/SCION Emulation Suite ---
void RunReconcile(const std::string& subcase, const std::string& algo, uint32_t seed, ControllerConfig ccfg) {
    // Matches live Linux 19-AS SCION testbed profiles (1200B UDP payload + ~134B SCION/IP/Eth wire framing
    // vs 1200B + 94B ns-3 framing; matched rate, propagation RTT, queue depth, duration, and stagger).
    std::mt19937 rng(seed * 2654435761u + 97u);
    std::map<std::string, double> out;

    if (subcase == "n1_clean_45m" || subcase == "n1_wire3_45m" || subcase == "n1_policer_25m") {
        double rate = (subcase == "n1_policer_25m") ? 25.0 : 45.0;
        double owd = (subcase == "n1_policer_25m") ? 10.0 : 15.0;
        uint32_t qp = (subcase == "n1_policer_25m") ? 12 : 195;
        double err = (subcase == "n1_wire3_45m") ? 0.03 : 0.0;
        double sim_s = (subcase == "n1_wire3_45m") ? 15.0 : 10.0, meas_s = 0.0;
        // Adjust effective link rate by SCION-vs-ns3 wire framing ratio (1294 / 1334 = 0.9700)
        // or keep nominal physical link rate (45M / 25M) — keep nominal physical rate directly!
        MultiHopScionNetwork net;
        auto s = net.CreateNode(), r1 = net.CreateNode(), r2 = net.CreateNode(), d = net.CreateNode();
        auto l0 = net.AddLink(s, r1, 500.0, 0.5);
        auto l1 = net.AddLink(r1, r2, rate, owd - 1.0, "fifo", qp, err);
        auto l2 = net.AddLink(r2, d, 500.0, 0.5);
        std::vector<Ptr<Node>> hn = {s, r1, r2, d};
        std::vector<LinkHandle> hl = {l0, l1, l2};
        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = net.RegisterScionPath(s, d, 0, hn, hl);
        ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 112; sp.dir_edges = {{102, 1, 112, 1}};
        ccfg.k_max = 1;
        ccfg.allow_ecn = false;
        auto h = InstallSapexFlow(s, d, ccfg, {sp}, eps, 1, 9000, 9100, 0.01, sim_s, meas_s, 1024);
        h.sender->pkt_bytes = 1200;
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        Simulator::Destroy();
        PrintJsonMetrics("RECONCILE", subcase, algo, seed, out);
        return;
    }

    if (subcase == "cubic_fifo_45m" || subcase == "cubic_fqcodel_45m" ||
        subcase == "bbr_fifo_45m" || subcase == "cubic_fifo_45m_mss1200" ||
        subcase == "cubic_fifo_45m_iso" || subcase == "bbr_fifo_45m_iso" ||
        subcase == "cubic_fifo_45m_iso_mss1200" || subcase == "cubic_fifo_45m_iso_simul" ||
        subcase == "cubic_fifo_45m_iso_sf") {
        bool is_fq = (subcase == "cubic_fqcodel_45m");
        bool is_bbr = (subcase == "bbr_fifo_45m" || subcase == "bbr_fifo_45m_iso");
        bool is_simul = (subcase == "cubic_fifo_45m_iso_simul");
        bool is_sf = (subcase == "cubic_fifo_45m_iso_sf");
        bool is_iso = (subcase == "cubic_fifo_45m_iso" || subcase == "bbr_fifo_45m_iso" ||
                       subcase == "cubic_fifo_45m_iso_mss1200" || is_simul || is_sf);
        uint32_t tcp_mss = (subcase == "cubic_fifo_45m_mss1200" || subcase == "cubic_fifo_45m_iso_mss1200") ? 1200u : 1448u;
        Config::SetDefault("ns3::TcpSocket::SegmentSize", UintegerValue(tcp_mss));
        if (is_iso && is_bbr) {
            // BBR isolation only; CUBIC uses standard RFC 5681 DelAckCount=2 matching real Linux ss -ti (6788 data / 3878 ACKs)
            Config::SetDefault("ns3::TcpSocket::DelAckCount", UintegerValue(1));
        }
        std::string qkind = is_fq ? "fq_codel" : "fifo";
        uint32_t qp = is_fq ? 260u : 195u;
        bool use_ecn = is_fq;
        ccfg.k_max = 1;
        ccfg.allow_ecn = ccfg.allow_ecn && use_ecn;

        MultiHopScionNetwork net;
        auto s = net.CreateNode(), d = net.CreateNode();
        auto cs = net.CreateNode(), cd = net.CreateNode();
        auto r1 = net.CreateNode(), r2 = net.CreateNode();
        auto bl = net.AddLink(r1, r2, 45.0, 14.0, qkind, qp);
        auto l0 = net.AddLink(s, r1, 500.0, 0.5);
        auto l1 = net.AddLink(r2, d, 500.0, 0.5);
        auto cl0 = net.AddLink(cs, r1, 500.0, 0.5);
        auto cl1 = net.AddLink(r2, cd, 500.0, 0.5);

        std::unordered_map<int, MultiHopScionNetwork::PathEndpoints> eps;
        eps[0] = net.RegisterScionPath(s, d, 0, {s, r1, r2, d}, {l0, bl, l1});
        ScionPathInfo sp; sp.path_id = 0; sp.dst_as = 112; sp.dir_edges = {{102, 1, 112, 1}};

        // Align exact steady-state overlap windows symmetrically with Linux run_v4_testbed_eval.py:
        //   cubic_fifo_45m_iso: [5.0, 26.0]s (21s) | bbr_fifo_45m_iso: [2.0, 11.0]s (9s)
        double comp_start = is_sf ? (0.45 + SeedUniform(rng, -0.02, 0.02)) : (is_simul ? 0.02 : 0.01);
        double sapex_start = is_sf ? 0.05 : (is_simul ? (0.05 + SeedUniform(rng, -0.01, 0.01)) : (1.5 + SeedUniform(rng, -0.05, 0.05)));
        double sapex_end = is_sf ? 26.0
                           : ((subcase == "cubic_fifo_45m_iso" || subcase == "cubic_fifo_45m_iso_mss1200" || is_simul) ? 26.0
                              : (subcase == "bbr_fifo_45m_iso" ? 11.0 : (sapex_start + 10.0)));
        double comp_end = is_iso ? sapex_end : 14.0;
        double meas_start = (is_sf || subcase == "cubic_fifo_45m_iso" || subcase == "cubic_fifo_45m_iso_mss1200") ? 5.0 : (is_iso ? 2.0 : sapex_start);
        auto comp = net.AddTcpFlow(cs, cd, {cs, r1, r2, cd}, {cl0, bl, cl1},
                                   is_bbr ? "TcpBbr" : "TcpCubic", 5001, comp_start, comp_end, meas_start, use_ecn);
        auto h = InstallSapexFlow(s, d, ccfg, {sp}, eps, 1, 9000, 9100, sapex_start, sapex_end, meas_start, 1024);
        h.sender->pkt_bytes = 1200;
        Simulator::Stop(Seconds(comp_end + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sapex_end - meas_start);
        double pg = out["goodput_mbps"], cg = comp->GetGoodputMbps();
        out["comp_mbps"] = cg;
        out["share_pct"] = (pg + cg > 0.01) ? (100.0 * pg / (pg + cg)) : 0.0;
        Simulator::Destroy();
        PrintJsonMetrics("RECONCILE", subcase, algo, seed, out);
        return;
    }

    if (subcase == "mp_2path_shared_20m" || subcase == "mp_2path_shared_20m_iso") {
        // Matches live bridge_lockin_20m (20 Mbps shared access bridge, 12ms+16ms=28ms OWD -> 56ms RTT, 200p FIFO, K=2, 16s).
        // Isolation subcase accounts for real 6-hop SCION+Ethernet wire framing measured by tcpdump (1334B vs ns-3 1290B ->
        // 19.34 Mbps payload-equivalent link) plus N=512 (capped from 720) shared-bridge catalog generating real shadow probes!
        bool is_iso = (subcase == "mp_2path_shared_20m_iso");
        ccfg.k_max = 2;
        ccfg.allow_ecn = false;
        double eff_rate = is_iso ? (20.0 * 1290.0 / 1334.0) : 20.0;
        OpaqueBottleneckTopo t;
        BuildOpaqueBottleneckTopo(t, 2, "src", eff_rate, 28.0, "fifo", 200, 28.0, 0.0, 12.0);
        if (is_iso) {
            // Expose 510 additional catalog paths sharing the same universal access bridge (matching 19-AS sciond cap=512)
            for (int pid = 2; pid < 512; ++pid) {
                t.eps[pid] = t.eps[pid % 2];
                ScionPathInfo sp = t.spaths[pid % 2];
                sp.path_id = pid;
                sp.dir_edges.push_back({static_cast<uint32_t>(30 + (pid % 16)), static_cast<uint16_t>(1 + (pid % 4)),
                                        static_cast<uint32_t>(50 + (pid / 16)), static_cast<uint16_t>(1 + ((pid / 4) % 4))});
                sp.Finalize();
                t.spaths.push_back(std::move(sp));
            }
        }
        double sim_s = 16.0, meas_s = 0.0;
        auto h = InstallSapexFlow(t.sapex_src, t.sapex_dst, ccfg, t.spaths, t.eps, 1, 9000, 9100, 0.01, sim_s, meas_s, 4096);
        h.sender->pkt_bytes = 1200;
        Simulator::Stop(Seconds(sim_s + 0.5));
        Simulator::Run();
        FillBasicSapexMetrics(out, h, sim_s - meas_s);
        Simulator::Destroy();
        PrintJsonMetrics("RECONCILE", subcase, algo, seed, out);
        return;
    }

    std::cerr << "Unknown RECONCILE subcase: " << subcase << "\n";
}

// ---------------------------------------------------------------------------
// 7. Main Entry Point
// ---------------------------------------------------------------------------

int main(int argc, char* argv[]) {
    std::string scenario = "T2-1";
    std::string subcase = "clean";
    std::string algo = "sapex_v4";
    uint32_t seed = 1;
    uint32_t heldout_seed = 20261214;
    bool rx_ts = true;
    bool ecn = true;
    bool coop = true;
    bool l4s = false;
    std::string ablate = "none";
    double sbd_alpha = 0.01;
    double lockin_eps = 0.16;
    double p4_deep_q = 1.00;
    double wrx_safety = 0.80;
    double slow_veto_thresh = 0.36;
    double t_curate = 1500.0;
    double b_slew = 0.22;
    double snr_rtt_ratio = 1.0;
    double snr_bg_frac = 0.0;

    CommandLine cmd(__FILE__);
    cmd.AddValue("scenario", "Scenario ID (T2-1..T2-10, T2-SNR, S-SCALE, S-COMB, S-SBD-LIFE, S-HELDOUT)", scenario);
    cmd.AddValue("subcase", "Scenario subcase", subcase);
    cmd.AddValue("algo", "Algorithm (sapex_v4|sapex_v4_ext_olia|mp_bbrv3_uncoupled|mpquic_olia|mp_balia|mp_wvegas|prague_mp|bbrv3_sp|leocc_sp|sp_cubic|sp_bbr|rfc8382_sbd|umcc_sbd|oracle_sbd|oracle_path|dpp_v32|greedy_disjoint|random_probe|blest_only|ecf_sched)", algo);
    cmd.AddValue("seed", "RNG run seed", seed);
    cmd.AddValue("heldout_seed", "Frozen held-out topology generator seed", heldout_seed);
    cmd.AddValue("rx_ts", "Allow Rx timestamps", rx_ts);
    cmd.AddValue("ecn", "Allow ECN", ecn);
    cmd.AddValue("coop", "Allow peer cooperation", coop);
    cmd.AddValue("l4s", "Enable L4S ECT(1)", l4s);
    cmd.AddValue("ablate", "Single-factor ablation (none|curation_ablation|peeling|active_sbd|null_power|edge_exon|cluster_cc|p3_wireless|p2_handover|wrx_gate|l4s_fallback|iface_aware)", ablate);
    cmd.AddValue("sbd_alpha", "Sensitivity override for SBD lifetime FWER alpha (default 0.01)", sbd_alpha);
    cmd.AddValue("lockin_eps", "Sensitivity override for Lock-In modulation eps (default 0.16)", lockin_eps);
    cmd.AddValue("p4_deep_q", "Sensitivity override for P5->P4 deep queue ratio (default 1.00)", p4_deep_q);
    cmd.AddValue("wrx_safety", "Sensitivity override for W_rx gate safety factor (default 0.80)", wrx_safety);
    cmd.AddValue("slow_veto_thresh", "Sensitivity override for v4.1 Tier-A slow passive veto threshold (default 0.36)", slow_veto_thresh);
    cmd.AddValue("t_curate", "Sensitivity override for T_curate_ms (default 1500)", t_curate);
    cmd.AddValue("b_slew", "Sensitivity override for slew bound b_slew (default 0.22)", b_slew);
    cmd.AddValue("snr_rtt_ratio", "T2-SNR competing TCP RTT ratio", snr_rtt_ratio);
    cmd.AddValue("snr_bg_frac", "T2-SNR background UDP cross-traffic fraction", snr_bg_frac);
    Config::SetDefault("ns3::TcpSocket::SegmentSize", UintegerValue(1400));
    Config::SetDefault("ns3::TcpSocket::RcvBufSize", UintegerValue(6291456));
    Config::SetDefault("ns3::TcpSocket::SndBufSize", UintegerValue(6291456));
    Config::SetDefault("ns3::TcpSocketBase::Sack", BooleanValue(true));
    Config::SetDefault("ns3::TcpSocketBase::Timestamp", BooleanValue(true));
    Config::SetDefault("ns3::TcpSocketState::EnablePacing", BooleanValue(true));

    cmd.Parse(argc, argv);

    RngSeedManager::SetSeed(12345);
    RngSeedManager::SetRun(seed);

    ControllerConfig ccfg;
    ApplyAlgoConfig(algo, ccfg);
    ccfg.allow_rx_ts = rx_ts;
    ccfg.allow_ecn = ecn;
    ccfg.allow_peer_coop = coop;
    if (l4s) ccfg.l4s_capable = true;
    ccfg.seed = seed;
    ccfg.t_curate_ms = t_curate;
    ccfg.b_slew = b_slew;
    ccfg.rk.sbd_alpha = sbd_alpha;
    ccfg.rk.lockin_eps = lockin_eps;
    ccfg.rk.p4_deep_q_ratio = p4_deep_q;
    ccfg.rk.wrx_safety = wrx_safety;
    ccfg.rk.slow_veto_thresh = slow_veto_thresh;

    if (ablate == "curation_ablation") ccfg.curation_algo = CurationAlgo::NaiveTopK;
    else if (ablate == "peeling") ccfg.rk.enable_peeling = false;
    else if (ablate == "active_sbd") ccfg.rk.enable_active_sbd = false;
    else if (ablate == "null_power") ccfg.rk.enable_null_power_coupling = false;
    else if (ablate == "edge_exon") ccfg.rk.enable_edge_exon = false;
    else if (ablate == "cluster_cc") ccfg.rk.enable_cluster_cubic_p4 = false;
    else if (ablate == "p3_wireless") ccfg.rk.enable_p3_wireless = false;
    else if (ablate == "p2_handover") ccfg.rk.enable_p2_handover = false;
    else if (ablate == "wrx_gate") ccfg.rk.enable_wrx_gate = false;
    else if (ablate == "l4s_fallback") ccfg.rk.enable_l4s_fallback = false;
    else if (ablate == "iface_aware") ccfg.rk.enable_iface_aware_sbd = false;
    else if (ablate != "none") {
        std::cerr << "Unknown ablation: " << ablate << "\n";
        return 1;
    }

    if (scenario == "T2-1") RunT2_1(subcase, algo, seed, ccfg);
    else if (scenario == "T2-2") RunT2_2(subcase, algo, seed, ccfg);
    else if (scenario == "T2-3") RunT2_3(subcase, algo, seed, ccfg);
    else if (scenario == "T2-4") RunT2_4(subcase, algo, seed, ccfg);
    else if (scenario == "T2-5") RunT2_5(subcase, algo, seed, ccfg);
    else if (scenario == "T2-6") RunT2_6(subcase, algo, seed, ccfg);
    else if (scenario == "T2-7") RunT2_7(subcase, algo, seed, ccfg);
    else if (scenario == "T2-8") RunT2_8(subcase, algo, seed, ccfg);
    else if (scenario == "T2-9") RunT2_9(subcase, algo, seed, ccfg);
    else if (scenario == "T2-10") RunT2_10(subcase, algo, seed, ccfg);
    else if (scenario == "T2-SNR") RunT2_SNR(subcase, algo, seed, ccfg, snr_rtt_ratio, snr_bg_frac);
    else if (scenario == "S-SCALE") RunScaleSuite(subcase, algo, seed, ccfg);
    else if (scenario == "S-COMB") RunCombinedImpairments(subcase, algo, seed, ccfg);
    else if (scenario == "S-SBD-LIFE") RunSbdLifetime(subcase, algo, seed, ccfg);
    else if (scenario == "S-HELDOUT") RunHeldoutSuite(subcase, algo, seed, heldout_seed, ccfg);
    else if (scenario == "RECONCILE") RunReconcile(subcase, algo, seed, ccfg);
    else {
        std::cerr << "Unknown scenario: " << scenario << "\n";
        return 1;
    }
    return 0;
}
