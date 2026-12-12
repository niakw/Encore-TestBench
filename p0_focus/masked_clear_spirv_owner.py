#!/usr/bin/env python3
"""Real PS5 MRT clear shader plus actual sparse-RT C++ owner and negative controls.

Host-only: does not prove a guest frame, Vulkan render pass, or PS5 graphics.
"""
import argparse
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def eight_slot_output(binary):
    require(len(binary) >= 20 and len(binary) % 4 == 0, "Invalid SPIR-V size")
    words = struct.unpack("<" + "I" * (len(binary) // 4), binary)
    require(words[0] == 0x07230203, "Not a SPIR-V module")
    pointers, arrays, constants, locations = {}, {}, {}, {}
    output_vars = []
    pos = 5
    while pos < len(words):
        word_count, opcode = words[pos] >> 16, words[pos] & 0xFFFF
        require(word_count >= 1 and pos + word_count <= len(words), "Malformed SPIR-V")
        inst = words[pos:pos + word_count]
        if opcode == 32 and word_count >= 4:  # OpTypePointer
            pointers[inst[1]] = (inst[2], inst[3])
        elif opcode == 28 and word_count >= 4:  # OpTypeArray
            arrays[inst[1]] = inst[3]
        elif opcode == 43 and word_count >= 4:  # OpConstant
            constants[inst[2]] = inst[3]
        elif opcode == 71 and word_count >= 4 and inst[2] == 30:  # Location
            locations[inst[1]] = inst[3]
        elif opcode == 59 and word_count >= 4 and inst[3] == 3:  # Output
            output_vars.append((inst[2], inst[1]))
        pos += word_count
    for variable_id, type_id in output_vars:
        pointer = pointers.get(type_id)
        if not pointer or pointer[0] != 3 or locations.get(variable_id) != 0:
            continue
        array_length_id = arrays.get(pointer[1])
        if array_length_id is not None and constants.get(array_length_id) == 8:
            return True
    return False


def check_sparse_color_owner(framebuffer_header, blit, directory):
    # Compile the exact production Framebuffer::HasAspectColorBit() body.
    # The only fixture-owned definitions are Vulkan handle/range layout and
    # the deterministic cases; never hand-copy the method under test.
    first = framebuffer_header.index(
        "    [[nodiscard]] bool HasAspectColorBit(size_t index) const noexcept {")
    end = framebuffer_header.index(
        "\n    [[nodiscard]] bool HasAspectDepthBit()", first)
    production_method = framebuffer_header[first:end]
    template = Path(__file__).with_name("native_sparse_color_owner.cpp").read_text()
    marker = "__PRODUCTION_HAS_COLOR_ASPECT__"
    require(template.count(marker) == 1, "Sparse color C++ fixture drift")
    # Reuse the production helper, not a copied implementation: the
    # subpass's blend attachmentCount must be the LAST guest slot + 1,
    # even when RT1 is absent and RT2 is bound.
    helper_start = blit.index("[[nodiscard]] u32 NumColorSlots(")
    helper_end = blit.index(
        "[[nodiscard]] VkSampleCountFlagBits SampleCountFlag(", helper_start)
    production_slots = blit[helper_start:helper_end]
    helper_marker = "__PRODUCTION_NUM_COLOR_SLOTS__"
    require(template.count(helper_marker) == 1, "Slot count C++ fixture drift")
    actual = template.replace(marker, production_method).replace(
        helper_marker, production_slots)
    old_method = """    [[nodiscard]] bool HasAspectColorBit(size_t index) const noexcept {
        return (image_ranges.at(rt_map[index]).aspectMask & VK_IMAGE_ASPECT_COLOR_BIT) != 0;
    }"""
    flags = ["-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror",
             "-UNDEBUG", "-D_GLIBCXX_ASSERTIONS", "-fsanitize=undefined",
             "-fno-sanitize-recover=all"]
    compiler = shutil.which("g++")
    require(compiler is not None, "g++ required for C++ sparse-RT owner test")
    def build_and_run(cxx, name, source, negative=False):
        source_file = directory / (name + ".cpp")
        executable = directory / name
        source_file.write_text(source)
        subprocess.run(
            [cxx, *flags, str(source_file), "-o", str(executable)],
            capture_output=True, text=True, check=True, timeout=90)
        result = subprocess.run(
            [str(executable)], cwd=directory,
            capture_output=True, text=True, timeout=12)
        if negative:
            require(result.returncode != 0 and
                    "Assertion" in result.stderr,
                    "Old sparse-slot bug not detected by compiled C++ witness")
        else:
            require(result.returncode == 0,
                    "Real sparse-slot C++ owner failed: " + result.stderr[-500:])
    for name in ("g++", "clang++"):
        cxx = shutil.which(name)
        require(cxx is not None, name + " required for positive host owner")
        build_and_run(cxx, "sparse-color-" + name.replace("+", "p"), actual)
    require(actual.count(production_method) == 1,
            "Actual native framebuffer method was not inserted")
    build_and_run(compiler, "sparse-color-old-mutation",
                  actual.replace(production_method, old_method), negative=True)
    # A packed-count mutant would create a blend state with only two
    # attachments for a framebuffer whose valid guest RT slots are 0 and 2.
    old_slots = """[[nodiscard]] u32 NumColorSlots(const Framebuffer* framebuffer) {
    u32 count = 0;
    for (u32 slot = 0; slot < VideoCommon::NUM_RT; ++slot) {
        count += framebuffer->ColorAttachmentView(slot) != VK_NULL_HANDLE;
    }
    return count;
}

"""
    build_and_run(compiler, "sparse-color-packed-count-mutation",
                  actual.replace(production_slots, old_slots), negative=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", type=Path, required=True)
    args = parser.parse_args()
    engine = args.engine.resolve()
    root = engine / "vendor/encore-active/eden/src"
    shader = root / "video_core/host_shaders/vulkan_color_clear.frag"
    cmake = (engine / "headless/vulkan.cmake").read_text()
    raster = (root / "video_core/renderer_vulkan/vulkan_rasterizer.cpp").read_text()
    blit = (root / "video_core/renderer_vulkan/blit_image.cpp").read_text()
    header = (root / "video_core/renderer_vulkan/blit_image.h").read_text()
    # Gate exactly the compiled PS5 owner and its header, not another fork.
    for marker in (
        'set(EDEN_MASKED_CLEAR_SOURCE',
        'eden-native-masked-clear-spv',
        'VULKAN_COLOR_CLEAR_FRAG_SPV',
        'target_include_directories(video_core BEFORE PRIVATE "${PORT_BUILD_DIR}/include")',
    ):
        require(marker in cmake, "PS5 shader selection drift: " + marker)
    require(
        "blit_image.ClearColor(framebuffer, regs.clear_surface.RT, color_mask" in raster,
        "PS5 rasterizer does not forward guest target slot")
    for marker in (
        "const ClearColorPipelineKey& key",
        ".attachmentCount = key.num_slots",
        ".pAttachments = color_blend_attachment_states.data()",
        "color_blend_attachment_states[key.color_slot]",
        "framebuffer->ColorAttachmentView(slot) != VK_NULL_HANDLE",
        "dst_framebuffer->ColorAttachmentView(color_slot) == VK_NULL_HANDLE",
    ):
        require(marker in blit, "Active clear pipeline drift: " + marker)
    framebuffer_header = (root / "video_core/renderer_vulkan/vk_texture_cache.h").read_text()
    framebuffer_cpp = (root / "video_core/renderer_vulkan/vk_texture_cache_cost.cpp").read_text()
    for statement in (
        "if (!depth_buffer || !depth_buffer->RenderTarget() ||",
        "if (!color_buffer || !color_buffer->RenderTarget())",
        "if (depth_buffer && depth_buffer->RenderTarget())",
    ):
        require(statement in framebuffer_cpp, "Null Vulkan view could be attached: " + statement)
    require("VkImageView ColorAttachmentView(u32 rt) const noexcept" in framebuffer_header,
            "PS5 framebuffer missing the immutable sparse-RT view accessor")
    require("ColorAttachment(" not in blit,
            "Masked-clear helper still uses upstream-only framebuffer API")
    require("std::vector<ClearColorPipelineKey> clear_color_keys;" in header,
            "Clear pipeline key fails to distinguish target slots")
    color_key = header.split("struct ClearColorPipelineKey {", 1)[1].split("};", 1)[0]
    stencil_key = header.split("struct BlitDepthStencilPipelineKey {", 1)[1].split("};", 1)[0]
    require("VkSampleCountFlagBits samples;" in color_key and
            "VkSampleCountFlagBits samples;" in stencil_key,
            "Masked color/stencil clear keys missing the framebuffer's MSAA samples")
    color_builder = blit.split(
        "VkPipeline BlitImageHelper::FindOrEmplaceClearColorPipeline(", 1)[1].split(
        "VkPipeline BlitImageHelper::FindOrEmplaceClearStencilPipeline(", 1)[0]
    stencil_builder = blit.split(
        "VkPipeline BlitImageHelper::FindOrEmplaceClearStencilPipeline(", 1)[1].split(
        "VkPipeline BlitImageHelper::FindOrEmplaceBlitColorMSAAPipeline(", 1)[0]
    for owner in (color_builder, stencil_builder):
        require(".rasterizationSamples = key.samples," in owner and
                ".pMultisampleState = &multisample_ci," in owner,
                "Masked clear does not use actual Vulkan framebuffer samples")
    require(".pDepthStencilState = &PIPELINE_NO_DEPTH_STENCIL_STATE_CREATE_INFO," in
            color_builder and "depthWriteEnable = VK_FALSE" in blit and
            "stencilTestEnable = VK_FALSE" in blit,
            "Masked color clear still corrupts the depth/stencil attachment")
    require(blit.count(".samples = dst_framebuffer->Samples(),") >= 2,
            "Color/stencil pipeline keys do not preserve the current sample count")
    source = shader.read_text()
    old_output = "layout(location = 0) out vec4 color[8];"
    old_body = "    for (int i = 0; i < 8; ++i) {\n        color[i] = clear_color;\n    }"
    require(source.count(old_output) == 1 and source.count(old_body) == 1,
            "Expected canonical eight-output clear fragment unavailable")
    compiler = shutil.which("glslangValidator")
    require(compiler is not None, "glslangValidator required for actual shader test")
    validator = shutil.which("spirv-val")
    with tempfile.TemporaryDirectory(prefix="encore-mrt-clear-") as directory:
        rootdir = Path(directory)
        check_sparse_color_owner(framebuffer_header, blit, rootdir)
        def compile_one(name, fragment):
            sourcefile = rootdir / (name + ".frag")
            output = rootdir / (name + ".spv")
            sourcefile.write_text(fragment)
            subprocess.run(
                [compiler, "-V", "--target-env", "spirv1.3",
                 "-DUseUniformBlock=1", "-o", str(output), str(sourcefile)],
                capture_output=True, text=True, check=True, timeout=45)
            if validator:
                subprocess.run([validator, "--target-env", "spv1.3", str(output)],
                               capture_output=True, text=True, check=True, timeout=45)
            return output.read_bytes()
        positive = compile_one("actual-eight", source)
        require(eight_slot_output(positive),
                "Actual shader does not expose eight color slots starting at location 0")
        # Negative control: compile the original scalar-output shader and
        # prove that the *same* binary interface inspector rejects it.
        old = source.replace(old_output, "layout(location = 0) out vec4 color;").replace(
            old_body, "    color = clear_color;")
        negative = compile_one("old-slot-zero", old)
        require(not eight_slot_output(negative),
                "Old wrong-target scalar fragment passed the new output interface gate")
    print("FC27_MRT_CLEAR_HOST_PASS shader=8_slots sparse_rt=real_cpp old_mutants=rejected msaa_depth=source_contract ps5=NOT_TESTED")


if __name__ == "__main__":
    main()
