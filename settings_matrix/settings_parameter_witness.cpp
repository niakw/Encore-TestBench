// SPDX-License-Identifier: GPL-3.0-or-later
// Native active C++ settings contracts, no PS5 hardware effect claimed.
#include "settings_store.h"
#include <cstdio>
#include <cstdlib>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unistd.h>
namespace {
void require(bool ok,const char* why){if(!ok)throw std::runtime_error(why);}
struct Temp {
    Temp(){char p[]="/tmp/encore-settings-XXXXXX";int fd=mkstemp(p);require(fd>=0,"mkstemp");close(fd);file=p;}
    ~Temp(){std::remove(file.c_str());}
    std::string file;
};
using namespace Eden;
constexpr std::uint64_t A=0x0100C49025D3E000ULL,B=0x0100000000001000ULL;
int video(){
    Temp t;int n=0;
    for(int backend:{0,1})for(int scale=0;scale<(int)std::size(kResolutionKeys);++scale){
        Preferences p{};p.backend=backend?GraphicsBackend::Vulkan:GraphicsBackend::OpenGL;p.resolution=scale;
        require(SavePreferences(p,t.file),"video scale save");auto g=LoadPreferences(t.file);
        require(g.resolution==scale && g.backend==p.backend,"video scale load");++n;
    }
    for(int v=0;v<(int)std::size(kOutputKeys);++v){
        Preferences p{};p.output=v;require(SavePreferences(p,t.file),"output save");
        require(LoadPreferences(t.file).output==v,"output load");++n;
    }
    for(int v=0;v<=6;++v){
        Preferences p{};p.upscaling_filter=v;require(SavePreferences(p,t.file),"upscale save");
        require(LoadPreferences(t.file).upscaling_filter==v,"upscale load");++n;
    }
    for(int v=0;v<(int)std::size(kAntiAliasingKeys);++v){
        Preferences p{};p.anti_aliasing=v;require(SavePreferences(p,t.file),"AA save");
        require(LoadPreferences(t.file).anti_aliasing==v,"AA load");++n;
    }
    for(int v=0;v<(int)std::size(kTextureAnisotropyKeys);++v){
        Preferences p{};p.texture_anisotropy=v;require(SavePreferences(p,t.file),"aniso save");
        require(LoadPreferences(t.file).texture_anisotropy==v,"aniso load");++n;
    }
    for(int v=0;v<(int)std::size(kRefreshKeys);++v){
        Preferences p{};p.refresh=v;require(SavePreferences(p,t.file),"refresh save");
        require(LoadPreferences(t.file).refresh==v,"refresh load");++n;
    }
    for(int v=0;v<(int)std::size(kFrameGenerationKeys);++v){
        Preferences p{};p.frame_generation=v;require(SavePreferences(p,t.file),"framegen save");
        require(LoadPreferences(t.file).frame_generation==v,"framegen load");++n;
    }
    for(int v:{0,25,50,100}){
        Preferences p{};p.fsr_sharpness=v;require(SavePreferences(p,t.file),"sharpness save");
        require(LoadPreferences(t.file).fsr_sharpness==v,"sharpness load");++n;
    }
    {Preferences p{};p.resolution=9;require(!SavePreferences(p,t.file),"invalid scale accepted");++n;}
    {Preferences p{};p.upscaling_filter=7;require(!SavePreferences(p,t.file),"legacy A4K filter accepted");++n;}
    {Preferences p{};p.anti_aliasing=8;require(!SavePreferences(p,t.file),"invalid AA accepted");++n;}
    {Preferences p{};p.fsr_sharpness=101;require(!SavePreferences(p,t.file),"invalid FSR sharpness accepted");++n;}
    std::printf("ENCORE_PARAMETERS family=video cases=%d status=PASS scope=CPP_PERSISTENCE gpu_effect=NOT_TESTED\n",n);return 0;
}
int per_title(){
    Temp t;int n=0;
    for(int v:{-1,0,1}){
        GameSettings g{};g.console_mode=v;require(SaveGameSettings(A,g,t.file),"docked save");
        require(LoadGameSettings(A,t.file).console_mode==v,"docked load");++n;
    }
    for(int v=-1;v<(int)std::size(kResolutionKeys);++v){
        GameSettings g{};g.resolution=v;require(SaveGameSettings(A,g,t.file),"game scale save");
        require(LoadGameSettings(A,t.file).resolution==v,"game scale load");++n;
    }
    for(int v=-1;v<=6;++v){
        GameSettings g{};g.upscaling_filter=v;require(SaveGameSettings(A,g,t.file),"game filter save");
        require(LoadGameSettings(A,t.file).upscaling_filter==v,"game filter load");++n;
    }
    for(int v=-1;v<(int)std::size(kAntiAliasingKeys);++v){
        GameSettings g{};g.anti_aliasing=v;require(SaveGameSettings(A,g,t.file),"game AA save");
        require(LoadGameSettings(A,t.file).anti_aliasing==v,"game AA load");++n;
    }
    for(int v=-1;v<(int)std::size(kFrameGenerationKeys);++v){
        GameSettings g{};g.frame_generation=v;require(SaveGameSettings(A,g,t.file),"game FG save");
        require(LoadGameSettings(A,t.file).frame_generation==v,"game FG load");++n;
    }
    for(int v:{-1,0,1}){
        GameSettings g{};g.renderer=v;require(SaveGameSettings(A,g,t.file),"game renderer save");
        require(LoadGameSettings(A,t.file).renderer==v,"game renderer load");++n;
    }
    for(int v:{-1,0,1}){
        GameSettings g{};g.controller_layout=v;require(SaveGameSettings(A,g,t.file),"game layout save");
        require(LoadGameSettings(A,t.file).controller_layout==v,"game layout load");++n;
    }
    {GameSettings g{};g.resolution=6;require(SaveGameSettings(A,g,t.file),"title setup");
     require(LoadGameSettings(B,t.file).resolution==-1,"title isolation");++n;}
    {GameSettings g{};g.output=3;require(!SaveGameSettings(A,g,t.file),"invalid output accepted");++n;}
    {GameSettings g{};g.console_mode=2;require(!SaveGameSettings(A,g,t.file),"invalid docked accepted");++n;}
    {GameSettings g{};g.neural_mode=2;g.renderer=0;
     require(!SaveGameSettings(A,g,t.file),"unsupported OpenGL neural accepted");++n;}
    std::printf("ENCORE_PARAMETERS family=per_title cases=%d status=PASS scope=CPP_PERSISTENCE ps5_apply=NOT_TESTED\n",n);return 0;
}
int audio_controls(){
    Temp t;int n=0;
    for(int v:{0,1,50,99,100}){
        Preferences p{};p.volume=v;require(SavePreferences(p,t.file),"volume save");
        require(LoadPreferences(t.file).volume==v,"volume load");++n;
    }
    for(int v:{0,50,70,100}){
        Preferences p{};p.menu_volume=v;require(SavePreferences(p,t.file),"menu volume save");
        require(LoadPreferences(t.file).menu_volume==v,"menu volume load");++n;
    }
    for(bool v:{false,true}){
        Preferences p{};p.mute=v;require(SavePreferences(p,t.file),"mute save");
        require(LoadPreferences(t.file).mute==v,"mute load");++n;
    }
    for(int v:{0,1}){
        Preferences p{};p.controller_layout=v;p.mapping=BaseMappingForLayout(v);
        require(SavePreferences(p,t.file),"pad layout save");
        auto got=LoadPreferences(t.file);
        require(got.controller_layout==v && got.mapping==p.mapping,"pad layout load");++n;
    }
    for(int v:{0,1,8,19,20}){
        Preferences p{};p.stick_deadzone=v;require(SavePreferences(p,t.file),"deadzone save");
        require(LoadPreferences(t.file).stick_deadzone==v,"deadzone load");++n;
    }
    for(int v:{0,1,50,100}){
        Preferences p{};p.vibration_strength=v;require(SavePreferences(p,t.file),"rumble save");
        require(LoadPreferences(t.file).vibration_strength==v,"rumble load");++n;
    }
    for(bool v:{false,true}){
        Preferences p{};p.vibration=v;require(SavePreferences(p,t.file),"vibration save");
        require(LoadPreferences(t.file).vibration==v,"vibration load");++n;
    }
    for(int v:{0,2,12,30}){
        Preferences p{};p.language=v;require(SavePreferences(p,t.file),"language save");
        require(LoadPreferences(t.file).language==v,"language load");++n;
    }
    {Preferences p{};p.volume=-1;require(!SavePreferences(p,t.file),"bad volume accepted");++n;}
    {Preferences p{};p.menu_volume=101;require(!SavePreferences(p,t.file),"bad menu volume accepted");++n;}
    {Preferences p{};p.stick_deadzone=21;require(!SavePreferences(p,t.file),"bad deadzone accepted");++n;}
    {Preferences p{};p.vibration_strength=101;require(!SavePreferences(p,t.file),"bad rumble accepted");++n;}
    std::printf("ENCORE_PARAMETERS family=audio_controls cases=%d status=PASS scope=CPP_PERSISTENCE pcm_latency=NOT_TESTED dualsense=NOT_TESTED multiplayer=NOT_TESTED\n",n);return 0;
}
}
int main(int argc,char** argv){
    try{
        require(argc==2,"family argument");
        std::string_view f=argv[1];
        if(f=="video")return video();
        if(f=="per_title")return per_title();
        if(f=="audio_controls")return audio_controls();
        throw std::runtime_error("unreviewed family");
    }catch(const std::exception& e){std::fprintf(stderr,"ENCORE_PARAMETERS status=FAIL cause=%s\n",e.what());return 1;}
}
