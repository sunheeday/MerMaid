// 차의 V3 토큰 라벨러(ctx_label.cpp)에 주행 파일의 LAB_CYC·LAB_EV를 그대로 넣어 고른 토큰을 낸다.
// 서버의 Python 라벨 빌더(server/reaction_labels.py)와 같은 결과인지 확인하는 용도 (server/tests/test_reaction_labels.py).
//   ctx_label_replay [seed] < events.tsv
// 입력: 한 줄에 "<kind>\t<sender>\t<value>" (주행 파일 ctx 표의 kind, sender, value를 그 순서대로).
//       LAB_CYC·LAB_EV만 쓰고 나머지 kind는 건너뛴다. "END\t\t{\"t\":T}"가 있으면 주행 끝 시각, 없으면 마지막 LAB_CYC의 t.
// 출력: 고른 토큰마다 "<passenger>\t<seq>\t<device>\t<label>" (Labeler::picks 순서)
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <string>

#include "ctx_label.hpp"
#include "json_min.hpp"

int main(int argc, char** argv) {
    const uint64_t seed = argc > 1 ? std::strtoull(argv[1], nullptr, 10) : 1;
    mm::ctx::Labeler lab;
    lab.ride_start(seed);
    double t_end = 0;
    bool have_end = false;
    std::string line;
    int n = 0;
    try {
        while (std::getline(std::cin, line)) {
            n++;
            const size_t a = line.find('\t'), b = a == std::string::npos ? a : line.find('\t', a + 1);
            if (b == std::string::npos) continue;
            const std::string kind = line.substr(0, a), who = line.substr(a + 1, b - a - 1);
            if (kind != "LAB_CYC" && kind != "LAB_EV" && kind != "END") continue;
            const mm::json::Value v = mm::json::parse(line.substr(b + 1));
            if (kind == "LAB_CYC") {
                const auto& ok = v.at("ok").arr;
                if (ok.size() != mm::ctx::kDevices) throw std::runtime_error("ok needs 3 values");
                const bool e[mm::ctx::kDevices] = {ok[0].number() != 0, ok[1].number() != 0, ok[2].number() != 0};
                const double t = v.at("t").number();
                lab.record_cycle(static_cast<uint64_t>(v.at("seq").number()), t, who, e);
                if (!have_end) t_end = t;
            } else if (kind == "LAB_EV") {
                const double t = v.at("t").number();
                const int dev = v.at("dev").integer();
                const bool on = v.at("on").number() != 0;
                if (v.at("user").number() != 0) lab.on_user(t, who, dev, on);
                else lab.on_auto(t, dev, who, on);
            } else {
                t_end = v.at("t").number();
                have_end = true;
            }
        }
    } catch (const std::exception& ex) {
        std::fprintf(stderr, "ctx_label_replay: line %d: %s\n", n, ex.what());
        return 1;
    }
    for (const mm::ctx::Pick& p : lab.picks(t_end))
        std::printf("%s\t%llu\t%d\t%d\n", p.passenger.c_str(), static_cast<unsigned long long>(p.seq), p.device, p.label);
    return 0;
}
