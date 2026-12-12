#!/usr/bin/env python3
"""Real PS5-selected Vulkan masked-clear shader interface, with scalar-output mutant.

This is a host SPIR-V check only. No PS5 build, guest draw, or framebuffer test.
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
    require("VkImageView ColorAttachmentView(u32 rt) const noexcept" in framebuffer_header,
            "PS5 framebuffer missing the immutable sparse-RT view accessor")
    require("ColorAttachment(" not in blit,
            "Masked-clear helper still uses upstream-only framebuffer API")
    require("std::vector<ClearColorPipelineKey> clear_color_keys;" in header,
            "Clear pipeline key fails to distinguish target slots")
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
    print("FC27_MRT_CLEAR_SPIRV_PASS actual=8_slots negative=scalar_rejected ps5=NOT_TESTED")


if __name__ == "__main__":
    main()
