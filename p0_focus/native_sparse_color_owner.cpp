// SPDX-FileCopyrightText: Copyright 2026 Eden Encore Project
// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only fixture: the method below is injected from the shipping
// Framebuffer header by masked_clear_spirv_owner.py.
#include <array>
#include <cassert>
#include <cstddef>
#include <cstdint>

using VkImageView = std::uintptr_t;
constexpr VkImageView VK_NULL_HANDLE = 0;
constexpr std::uint32_t VK_IMAGE_ASPECT_COLOR_BIT = 0x1;
constexpr std::size_t NUM_RT = 8;
struct SubresourceRange {
    std::uint32_t aspectMask{};
};
class Framebuffer {
public:
    std::array<VkImageView, NUM_RT> color_attachment_views{};
    std::array<SubresourceRange, NUM_RT> color_attachment_ranges{};
    // Only the negative mutation uses the old packed mapping.
    std::array<SubresourceRange, 9> image_ranges{};
    std::array<std::size_t, NUM_RT> rt_map{};
__PRODUCTION_HAS_COLOR_ASPECT__
};
int main() {
    Framebuffer f{};
    f.color_attachment_views[0] = 1;
    f.color_attachment_ranges[0].aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    f.image_ranges[0].aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    assert(f.HasAspectColorBit(0));
    // With RT0 bound, every unbound slot must NOT inherit RT0's aspect.
    assert(!f.HasAspectColorBit(1));
    assert(!f.HasAspectColorBit(7));
    assert(!f.HasAspectColorBit(NUM_RT));
    f.color_attachment_views[2] = 2;
    f.color_attachment_ranges[2].aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    assert(f.HasAspectColorBit(2));
    f.color_attachment_views[2] = VK_NULL_HANDLE;
    assert(!f.HasAspectColorBit(2));
    f.color_attachment_views[2] = 2;
    f.color_attachment_ranges[2].aspectMask = 0;
    assert(!f.HasAspectColorBit(2));
}
