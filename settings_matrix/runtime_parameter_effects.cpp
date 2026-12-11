// SPDX-License-Identifier: GPL-3.0-or-later
// Exercise active Encore native parameter consumers, not a copied policy model.
// Host Linux proves dispatch and safety contracts, not PS5 audiovisual output.
#include "settings_store.h"
#include "display_refresh.h"
#include "button_mapping.h"
#include "ps5_guest_system_button_route.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unistd.h>

namespace {
void require(bool ok, const char* cause) {
    if (!ok) throw std::runtime_error(cause);
}
struct Temp {
    Temp() {
        char file[] = "/tmp/encore-native-effects-XXXXXX";
        const int fd=mkstemp(file);
        require(fd>=0, "cannot create settings fixture");
        close(fd);
        path=file;
    }
    ~Temp() { std::remove(path.c_str()); }
    std::string path;
};
constexpr std::uint64_t A=0x0100C49025D3E000ULL;
int audio_gain() {
    using namespace Eden;
    Temp file;
    int cases=0;
    for (int volume : {0, 1, 25, 50, 75, 99, 100}) {
        for (bool mute : {false,true}) {
            Preferences settings{};
            settings.volume=volume;
            settings.mute=mute;
            require(SavePreferences(settings,file.path),"native audio prefs save");
            const auto loaded=LoadPreferences(file.path);
            const int expected=mute ? 0 : (0x8000 * volume / 100);
            const int actual=AudioVolume(loaded);
            require(actual==expected, "native sceAudioOutSetVolume gain mismatch");
            require(actual>=0 && actual<=0x8000,"volume gain out of range");
            ++cases;
        }
    }
    std::printf(
        "ENCORE_PARAMETER_EFFECT family=audio_gain cases=%d status=PASS "
        "active_consumer=AudioVolume AudioOutDevice=NOT_INVOKED PCM_LATENCY=NOT_TESTED\n",cases);
    return 0;
}
int frame_pacing() {
    using namespace Eden::Display;
    int cases=0;
    auto reset=[&](int output,int game) {
        ResetSkipFrameTracking();
        output_millihertz.store(output,std::memory_order_relaxed);
        game_millihertz.store(game,std::memory_order_relaxed);
    };
    for (const int output : {0, 59940, 60000, 119880, 120000}) {
        for (const int game : {30000, 60000, 63000, 120000, 240000}) {
            if (output==0 || game<=output+output/20) {
                reset(output,game);
                require(!SkipFrame(),"under-rate renderer dropped a frame");
                require(!SkipFrame(),"under-rate renderer dropped a second frame");
                require(skipped_frames.load()==0,"false skip counter");
                ++cases;
            }
        }
    }
    for (const int output : {59940,60000,119880,120000}) {
        const int game=output*2;
        reset(output,game);
        require(!SkipFrame(),"first frame after reset dropped");
        require(SkipFrame(),"back-to-back excessive frame failed to drop");
        require(skipped_frames.load()==1,"skip count failed to increment");
        // Force a completed prior frame well beyond any 60/120 Hz spacing;
        // the production function still samples the real monotonic clock.
        const auto now=std::chrono::steady_clock::now().time_since_epoch();
        const auto ns=std::chrono::duration_cast<std::chrono::nanoseconds>(now).count();
        last_shown_frame_ns.store(ns-30'000'000LL,std::memory_order_relaxed);
        require(!SkipFrame(),"eligible later frame was dropped");
        require(SkipFrame(),"immediately duplicate frame was presented");
        require(skipped_frames.load()==2,"skip counter after resumed present");
        ResetSkipFrameTracking();
        require(!SkipFrame(),"first frame after next title session dropped");
        require(skipped_frames.load()==0,"next title inherited skip statistics");
        ++cases;
    }
    // Refresh and frame-generation selectors are separate native live state.
    requested_hz.store(120);
    output_width.store(2560);
    output_height.store(1440);
    frame_generation_method.store(2);
    require(requested_hz.load()==120 && output_width.load()==2560 &&
            output_height.load()==1440 && frame_generation_method.load()==2,
            "native display state publication");
    ++cases;
    std::printf(
        "ENCORE_PARAMETER_EFFECT family=frame_pacing cases=%d status=PASS "
        "active_consumer=Display::SkipFrame GPU_present=NOT_TESTED TV_120Hz=NOT_TESTED\n",cases);
    return 0;
}
int controller_route() {
    using namespace Eden;
    Temp file;
    int cases=0;
    for (int layout : {0,1}) {
        Preferences global{};
        global.controller_layout=layout;
        global.mapping=BaseMappingForLayout(layout);
        require(SavePreferences(global,file.path),"global controller layout save");
        const auto saved_global=LoadPreferences(file.path);
        for (int title_layout : {-1,0,1}) {
            GameSettings title{};
            title.controller_layout=title_layout;
            require(SaveGameSettings(A,title,file.path),"title layout save");
            const auto saved_title=LoadGameSettings(A,file.path);
            const auto session=ResolveSessionButtonMapping(
                saved_global.controller_layout,saved_global.mapping,
                saved_title.controller_layout,saved_title.own_mapping,saved_title.mapping);
            const int expected_layout=title_layout<0?layout:title_layout;
            require(session.layout==expected_layout, "effective title layout");
            require(session.buttons==BaseMappingForLayout(expected_layout),
                    "effective native face button mapping");
            require(ValidMapping(session.buttons),"effective native mapping invalid");
            require(MappedTo(session.buttons,pad_cross)==
                    (expected_layout==0?game_a:game_b),
                    "Cross must map to correct guest action");
            require(CompatibleWithPlayStationActionGlyphs(session)==
                    (expected_layout==0),"wrong glyph atlas allowed");
            ++cases;
        }
    }
    for (int target : {pad_circle,pad_square,pad_triangle,pad_l1}) {
        GameSettings title{};
        title.controller_layout=0;
        title.own_mapping=true;
        title.mapping=Assign(kPlayStationMapping,game_a,target);
        require(ValidMapping(title.mapping),"custom mapping duplicated button");
        require(SaveGameSettings(A,title,file.path),"custom title map save");
        const auto saved=LoadGameSettings(A,file.path);
        require(saved.own_mapping && saved.mapping==title.mapping,
                "per-title custom map lost after reload");
        const auto session=ResolveSessionButtonMapping(
            0,kPlayStationMapping,saved.controller_layout,
            saved.own_mapping,saved.mapping);
        require(MappedTo(session.buttons,target)==game_a,"custom guest action unmapped");
        require(!CompatibleWithPlayStationActionGlyphs(session),
                "custom mapping selected incorrect PS action glyphs");
        ++cases;
    }
    GuestSystemButtonRoute shortcut{};
    require(!shortcut.Observe(false,false,false),"idle HOME spurious");
    require(shortcut.Observe(true,true,false),"HOME chord not recognized");
    require(shortcut.BlockChordButtons(),"HOME chord not suppressed");
    require(!shortcut.Observe(false,true,false),"HOME repeated on partial release");
    require(shortcut.BlockChordButtons(),"HOME leaked Options after partial release");
    require(!shortcut.Observe(false,false,false),"HOME after final release");
    require(!shortcut.BlockChordButtons(),"HOME suppression persisted after release");
    require(!shortcut.Observe(true,true,true),"unrelated touch shortcut became HOME");
    ++cases;
    std::printf(
        "ENCORE_PARAMETER_EFFECT family=controller_route cases=%d status=PASS "
        "active_consumer=ResolveSessionButtonMapping HOME_chord=PASS "
        "DualSense_physical=NOT_TESTED two_client_gameplay=NOT_TESTED\n",cases);
    return 0;
}
}
int main(int argc,char** argv) {
    try {
        require(argc==2,"pass audio_gain, frame_pacing or controller_route");
        std::string_view family=argv[1];
        if(family=="audio_gain")return audio_gain();
        if(family=="frame_pacing")return frame_pacing();
        if(family=="controller_route")return controller_route();
        throw std::runtime_error("unreviewed parameter family");
    } catch (const std::exception& e) {
        std::fprintf(stderr,"ENCORE_PARAMETER_EFFECT status=FAIL cause=%s\n",e.what());
        return 1;
    }
}
