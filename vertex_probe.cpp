// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only differential witness: the exact captured vertex shader, but
// deliberately synthetic resources and static state. Optional fragment-only
// differential uses a synthetic vertex shader and one valid sampled image.
// Not a game replay.
#include <vulkan/vulkan.h>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <vector>

static void check(VkResult result, const char* phase) {
    if (result != VK_SUCCESS) {
        std::printf("VERTEX_PROBE_FAIL phase=%s vk_result=%d\n", phase, int(result));
        throw std::runtime_error(phase);
    }
}
static int skip(const char* reason) {
    std::printf("VERTEX_PROBE_UNAVAILABLE reason=%s\n", reason);
    return 77;
}
static void phase(const char* name) {
    std::printf("VERTEX_PROBE_PHASE %s\n", name);
}
struct Buffer {
    VkBuffer buffer{};
    VkDeviceMemory memory{};
};
int main(int argc, char** argv) try {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc != 2 && argc != 3 && argc != 4) return 2;
    const bool fragment = argc >= 3;
    const bool push = argc == 4;
    if (push && std::strcmp(argv[3], "push") != 0) return 2;
    std::ifstream in(argv[1], std::ios::binary | std::ios::ate);
    if (!in) return 2;
    const auto length = in.tellg();
    if (length < 20 || length > 1024*1024 || length % 4) return 2;
    std::vector<uint32_t> words(static_cast<size_t>(length) / 4);
    in.seekg(0);
    if (!in.read(reinterpret_cast<char*>(words.data()), length) ||
        words[0] != 0x07230203U) return 2;

    VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.pApplicationName = fragment ? "Encore fragment-only witness" : "Encore vertex-only witness";
    app.apiVersion = VK_API_VERSION_1_3;
    VkInstanceCreateInfo ici{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ici.pApplicationInfo = &app;
    VkInstance instance{};
    check(vkCreateInstance(&ici, nullptr, &instance), "instance");
    uint32_t count{};
    check(vkEnumeratePhysicalDevices(instance, &count, nullptr), "enumerate");
    if (count != 1) return skip("expected one explicitly selected host ICD device");
    VkPhysicalDevice physical{};
    check(vkEnumeratePhysicalDevices(instance, &count, &physical), "enumerate");
    const char* push_extension = VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME;
    if (push) {
        uint32_t extension_count{};
        check(vkEnumerateDeviceExtensionProperties(physical, nullptr, &extension_count, nullptr),
              "device-extension-count");
        std::vector<VkExtensionProperties> extensions(extension_count);
        check(vkEnumerateDeviceExtensionProperties(physical, nullptr, &extension_count, extensions.data()),
              "device-extensions");
        bool found{};
        for (const auto& extension : extensions)
            found |= std::strcmp(extension.extensionName, push_extension) == 0;
        if (!found) return skip("push descriptor extension unavailable");
    }
    VkPhysicalDevicePushDescriptorPropertiesKHR push_properties{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PUSH_DESCRIPTOR_PROPERTIES_KHR};
    VkPhysicalDeviceFloatControlsProperties float_controls{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FLOAT_CONTROLS_PROPERTIES};
    VkPhysicalDeviceProperties2 props{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
    props.pNext = &float_controls;
    if (push) float_controls.pNext = &push_properties;
    vkGetPhysicalDeviceProperties2(physical, &props);
    if (push && push_properties.maxPushDescriptors < 2)
        return skip("push descriptor capacity");
    std::printf("VERTEX_PROBE_DEVICE %s driver=%u api=%u\n",
                props.properties.deviceName, props.properties.driverVersion,
                props.properties.apiVersion);
    if (props.properties.apiVersion < VK_API_VERSION_1_3 ||
        props.properties.limits.maxUniformBufferRange < 65536 ||
        !float_controls.shaderSignedZeroInfNanPreserveFloat32)
        return skip("shader device contract");
    VkPhysicalDeviceVulkan12Features supported12{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
    VkPhysicalDeviceFeatures2 supported{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2};
    supported.pNext = &supported12;
    vkGetPhysicalDeviceFeatures2(physical, &supported);
    if (!supported12.uniformBufferStandardLayout || !supported.features.robustBufferAccess ||
        !supported.features.pipelineStatisticsQuery || !supported.features.shaderImageGatherExtended)
        return skip("required UBO, robustness or pipeline-statistics feature");
    if (fragment && (!supported12.shaderFloat16 ||
                     !float_controls.shaderSignedZeroInfNanPreserveFloat16))
        return skip("required fragment float16 contract");
    uint32_t nq{};
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &nq, nullptr);
    std::vector<VkQueueFamilyProperties> families(nq);
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &nq, families.data());
    uint32_t family = 0;
    while (family < nq && !(families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ++family;
    if (family == nq) return skip("graphics queue");
    const float priority = 1.0f;
    VkDeviceQueueCreateInfo qci{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    qci.queueFamilyIndex = family;
    qci.queueCount = 1;
    qci.pQueuePriorities = &priority;
    VkPhysicalDeviceFeatures enabled{};
    enabled.robustBufferAccess = VK_TRUE;
    enabled.pipelineStatisticsQuery = VK_TRUE;
    enabled.shaderImageGatherExtended = VK_TRUE;
    VkPhysicalDeviceVulkan12Features enabled12{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
    enabled12.uniformBufferStandardLayout = VK_TRUE;
    enabled12.shaderFloat16 = fragment ? VK_TRUE : VK_FALSE;
    VkDeviceCreateInfo dci{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dci.pNext = &enabled12;
    dci.queueCreateInfoCount = 1;
    dci.pQueueCreateInfos = &qci;
    dci.pEnabledFeatures = &enabled;
    if (push) {
        dci.enabledExtensionCount = 1;
        dci.ppEnabledExtensionNames = &push_extension;
    }
    VkDevice device{};
    check(vkCreateDevice(physical, &dci, nullptr, &device), "device");
    VkQueue queue{};
    vkGetDeviceQueue(device, family, 0, &queue);
    phase("device-created-standard-layout-enabled");
    VkPhysicalDeviceMemoryProperties mem{};
    vkGetPhysicalDeviceMemoryProperties(physical, &mem);
    auto make_buffer = [&](VkDeviceSize size, VkBufferUsageFlags usage, const void* src) {
        Buffer b{};
        VkBufferCreateInfo ci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
        ci.size = size;
        ci.usage = usage;
        ci.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
        check(vkCreateBuffer(device, &ci, nullptr, &b.buffer), "buffer");
        VkMemoryRequirements req{};
        vkGetBufferMemoryRequirements(device, b.buffer, &req);
        const auto flags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
        uint32_t type = 0;
        while (type < mem.memoryTypeCount &&
               (!(req.memoryTypeBits & (1U << type)) ||
                (mem.memoryTypes[type].propertyFlags & flags) != flags)) ++type;
        if (type == mem.memoryTypeCount) throw std::runtime_error("host coherent memory unavailable");
        VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
        ai.allocationSize = req.size;
        ai.memoryTypeIndex = type;
        check(vkAllocateMemory(device, &ai, nullptr, &b.memory), "memory");
        check(vkBindBufferMemory(device, b.buffer, b.memory, 0), "bind-buffer");
        void* mapped{};
        check(vkMapMemory(device, b.memory, 0, size, 0, &mapped), "map");
        std::memcpy(mapped, src, static_cast<size_t>(size));
        vkUnmapMemory(device, b.memory);
        return b;
    };
    std::array<float, 16384> uniforms{};
    for (size_t i = 0; i < uniforms.size(); ++i)
        uniforms[i] = (i % 5 == 0) ? 1.0f : 0.0f;
    const std::array<float, 36> vertices{
        -0.5f,-0.5f,0,1, 1,0,0,1, 0,0,0,1,
         0.5f,-0.5f,0,1, 0,1,0,1, 1,0,0,1,
         0.0f, 0.5f,0,1, 0,0,1,1, 0,1,0,1};
    const auto ubo = make_buffer(sizeof(uniforms), VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT, uniforms.data());
    const auto vbo = make_buffer(sizeof(vertices), VK_BUFFER_USAGE_VERTEX_BUFFER_BIT, vertices.data());
    struct Image {
        VkImage image{};
        VkDeviceMemory memory{};
        VkImageView view{};
    };
    constexpr VkFormat image_format = VK_FORMAT_R8G8B8A8_UNORM;
    const auto make_image = [&](uint32_t extent, VkImageUsageFlags usage) {
        Image im{};
        VkImageCreateInfo ci{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
        ci.imageType = VK_IMAGE_TYPE_2D;
        ci.format = image_format;
        ci.extent = {extent, extent, 1};
        ci.mipLevels = ci.arrayLayers = 1;
        ci.samples = VK_SAMPLE_COUNT_1_BIT;
        ci.tiling = VK_IMAGE_TILING_OPTIMAL;
        ci.usage = usage;
        ci.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
        ci.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
        check(vkCreateImage(device, &ci, nullptr, &im.image), "image");
        VkMemoryRequirements req{};
        vkGetImageMemoryRequirements(device, im.image, &req);
        uint32_t type = 0;
        while (type < mem.memoryTypeCount && !(req.memoryTypeBits & (1U << type))) ++type;
        if (type == mem.memoryTypeCount) throw std::runtime_error("image memory unavailable");
        VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
        ai.allocationSize = req.size;
        ai.memoryTypeIndex = type;
        check(vkAllocateMemory(device, &ai, nullptr, &im.memory), "image-memory");
        check(vkBindImageMemory(device, im.image, im.memory, 0), "bind-image");
        VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vi.image = im.image;
        vi.viewType = VK_IMAGE_VIEW_TYPE_2D;
        vi.format = image_format;
        vi.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        check(vkCreateImageView(device, &vi, nullptr, &im.view), "image-view");
        return im;
    };
    Image texture{}, target{};
    VkSampler sampler{};
    const uint32_t extent = fragment ? 8 : 1;
    if (fragment) {
        texture = make_image(1, VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT);
        target = make_image(extent, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT);
        VkSamplerCreateInfo sci{VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO};
        sci.magFilter = sci.minFilter = VK_FILTER_NEAREST;
        sci.mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST;
        sci.addressModeU = sci.addressModeV = sci.addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE;
        sci.maxLod = 0.0f;
        check(vkCreateSampler(device, &sci, nullptr, &sampler), "sampler");
    }
    const std::array<VkDescriptorSetLayoutBinding, 2> descriptor_bindings{{
        {0, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1, VK_SHADER_STAGE_VERTEX_BIT, nullptr},
        {1, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, nullptr}}};
    VkDescriptorSetLayoutCreateInfo dlci{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    if (push) dlci.flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR;
    dlci.bindingCount = fragment ? 2 : 1;
    dlci.pBindings = descriptor_bindings.data();
    VkDescriptorSetLayout dsl{};
    check(vkCreateDescriptorSetLayout(device, &dlci, nullptr, &dsl), "descriptor-layout");
    VkDescriptorPool pool{};
    VkDescriptorSet set{};
    const VkDescriptorBufferInfo bi{ubo.buffer, 0, sizeof(uniforms)};
    const VkDescriptorImageInfo ii{sampler, texture.view, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
    if (!push) {
        const std::array<VkDescriptorPoolSize, 2> ps{{
            {VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1},
            {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1}}};
        VkDescriptorPoolCreateInfo dpci{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
        dpci.maxSets = 1;
        dpci.poolSizeCount = fragment ? 2 : 1;
        dpci.pPoolSizes = ps.data();
        check(vkCreateDescriptorPool(device, &dpci, nullptr, &pool), "descriptor-pool");
        VkDescriptorSetAllocateInfo dsai{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
        dsai.descriptorPool = pool;
        dsai.descriptorSetCount = 1;
        dsai.pSetLayouts = &dsl;
        check(vkAllocateDescriptorSets(device, &dsai, &set), "descriptor-set");
        VkWriteDescriptorSet write{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET};
        write.dstSet = set;
        write.descriptorCount = 1;
        write.descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;
        write.pBufferInfo = &bi;
        vkUpdateDescriptorSets(device, 1, &write, 0, nullptr);
        if (fragment) {
            VkWriteDescriptorSet image_write{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET};
            image_write.dstSet = set;
            image_write.dstBinding = 1;
            image_write.descriptorCount = 1;
            image_write.descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
            image_write.pImageInfo = &ii;
            vkUpdateDescriptorSets(device, 1, &image_write, 0, nullptr);
        }
    }
    VkPipelineLayoutCreateInfo plci{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    plci.setLayoutCount = 1;
    plci.pSetLayouts = &dsl;
    VkPipelineLayout layout{};
    check(vkCreatePipelineLayout(device, &plci, nullptr, &layout), "pipeline-layout");
    union ProbeDescriptorEntry {
        VkDescriptorBufferInfo buffer;
        VkDescriptorImageInfo image;
    };
    std::array<ProbeDescriptorEntry, 2> payload{};
    payload[0].buffer = bi;
    payload[1].image = ii;
    VkDescriptorUpdateTemplate update_template{};
    PFN_vkCmdPushDescriptorSetWithTemplateKHR push_template{};
    if (push) {
        push_template = reinterpret_cast<PFN_vkCmdPushDescriptorSetWithTemplateKHR>(
            vkGetDeviceProcAddr(device, "vkCmdPushDescriptorSetWithTemplateKHR"));
        if (!push_template) return skip("push template entry point unavailable");
        const std::array<VkDescriptorUpdateTemplateEntry, 2> entries{{
            {0, 0, 1, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 0, sizeof(ProbeDescriptorEntry)},
            {1, 0, 1, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
             sizeof(ProbeDescriptorEntry), sizeof(ProbeDescriptorEntry)}}};
        VkDescriptorUpdateTemplateCreateInfo info{VK_STRUCTURE_TYPE_DESCRIPTOR_UPDATE_TEMPLATE_CREATE_INFO};
        info.descriptorUpdateEntryCount = static_cast<uint32_t>(entries.size());
        info.pDescriptorUpdateEntries = entries.data();
        info.templateType = VK_DESCRIPTOR_UPDATE_TEMPLATE_TYPE_PUSH_DESCRIPTORS_KHR;
        info.descriptorSetLayout = dsl;
        info.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
        info.pipelineLayout = layout;
        info.set = 0;
        check(vkCreateDescriptorUpdateTemplate(device, &info, nullptr, &update_template),
              "push-descriptor-template");
    }
    VkShaderModuleCreateInfo smci{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    smci.codeSize = words.size()*sizeof(uint32_t);
    smci.pCode = words.data();
    VkShaderModule module{};
    check(vkCreateShaderModule(device, &smci, nullptr, &module), "shader-module");
    VkShaderModule fs_module{};
    if (fragment) {
        std::ifstream fs(argv[2], std::ios::binary | std::ios::ate);
        if (!fs) return 2;
        const auto fs_length = fs.tellg();
        if (fs_length < 20 || fs_length > 1024*1024 || fs_length % 4) return 2;
        std::vector<uint32_t> fs_words(static_cast<size_t>(fs_length) / 4);
        fs.seekg(0);
        if (!fs.read(reinterpret_cast<char*>(fs_words.data()), fs_length) ||
            fs_words[0] != 0x07230203U) return 2;
        smci.codeSize = fs_words.size() * sizeof(uint32_t);
        smci.pCode = fs_words.data();
        check(vkCreateShaderModule(device, &smci, nullptr, &fs_module), "fragment-module");
    }
    VkAttachmentDescription color{};
    color.format = image_format;
    color.samples = VK_SAMPLE_COUNT_1_BIT;
    color.loadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE;
    color.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
    color.stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE;
    color.stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE;
    color.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
    color.finalLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    const VkAttachmentReference color_ref{0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
    VkSubpassDescription subpass{};
    subpass.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
    if (fragment) {
        subpass.colorAttachmentCount = 1;
        subpass.pColorAttachments = &color_ref;
    }
    VkRenderPassCreateInfo rpci{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
    rpci.subpassCount = 1;
    rpci.pSubpasses = &subpass;
    if (fragment) {
        rpci.attachmentCount = 1;
        rpci.pAttachments = &color;
    }
    VkRenderPass pass{};
    check(vkCreateRenderPass(device, &rpci, nullptr, &pass), "render-pass");
    VkFramebufferCreateInfo fbci{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
    fbci.renderPass = pass;
    fbci.width = fbci.height = extent;
    fbci.layers = 1;
    if (fragment) {
        fbci.attachmentCount = 1;
        fbci.pAttachments = &target.view;
    }
    VkFramebuffer fb{};
    check(vkCreateFramebuffer(device, &fbci, nullptr, &fb), "framebuffer");
    VkPipelineShaderStageCreateInfo vs{VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO};
    vs.stage = VK_SHADER_STAGE_VERTEX_BIT;
    vs.module = module;
    vs.pName = "main";
    VkVertexInputBindingDescription vb{0, 48, VK_VERTEX_INPUT_RATE_VERTEX};
    const std::array<VkVertexInputAttributeDescription, 3> attrs{{
        {0,0,VK_FORMAT_R32G32B32A32_SFLOAT,0},
        {1,0,VK_FORMAT_R32G32B32A32_SFLOAT,16},
        {2,0,VK_FORMAT_R32G32B32A32_SFLOAT,32}}};
    VkPipelineVertexInputStateCreateInfo vi{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    vi.vertexBindingDescriptionCount = 1;
    vi.pVertexBindingDescriptions = &vb;
    vi.vertexAttributeDescriptionCount = attrs.size();
    vi.pVertexAttributeDescriptions = attrs.data();
    VkPipelineInputAssemblyStateCreateInfo ia{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
    ia.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    const VkViewport viewport{0,0,static_cast<float>(extent),static_cast<float>(extent),0,1};
    const VkRect2D scissor{{0,0},{extent,extent}};
    VkPipelineViewportStateCreateInfo vp{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    vp.viewportCount = vp.scissorCount = 1;
    vp.pViewports = &viewport;
    vp.pScissors = &scissor;
    VkPipelineRasterizationStateCreateInfo rs{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    rs.rasterizerDiscardEnable = fragment ? VK_FALSE : VK_TRUE;
    rs.polygonMode = VK_POLYGON_MODE_FILL;
    rs.cullMode = VK_CULL_MODE_NONE;
    rs.frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE;
    rs.lineWidth = 1;
    VkGraphicsPipelineCreateInfo gp{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
    VkPipelineShaderStageCreateInfo fs{VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO};
    fs.stage = VK_SHADER_STAGE_FRAGMENT_BIT;
    fs.module = fs_module;
    fs.pName = "main";
    const std::array stages{vs, fs};
    VkPipelineMultisampleStateCreateInfo ms{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
    ms.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
    VkPipelineColorBlendAttachmentState blend{};
    blend.colorWriteMask = VK_COLOR_COMPONENT_R_BIT | VK_COLOR_COMPONENT_G_BIT |
                           VK_COLOR_COMPONENT_B_BIT | VK_COLOR_COMPONENT_A_BIT;
    VkPipelineColorBlendStateCreateInfo cb{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
    cb.attachmentCount = 1;
    cb.pAttachments = &blend;
    gp.stageCount = fragment ? 2 : 1;
    gp.pStages = stages.data();
    gp.pMultisampleState = fragment ? &ms : nullptr;
    gp.pColorBlendState = fragment ? &cb : nullptr;
    gp.pVertexInputState = &vi;
    gp.pInputAssemblyState = &ia;
    gp.pViewportState = &vp;
    gp.pRasterizationState = &rs;
    gp.layout = layout;
    gp.renderPass = pass;
    phase("pipeline-create");
    VkPipeline pipeline{};
    check(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &gp, nullptr, &pipeline), "pipeline");
    phase("pipeline-created");
    VkQueryPoolCreateInfo qpci{VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
    qpci.queryType = VK_QUERY_TYPE_PIPELINE_STATISTICS;
    qpci.queryCount = 1;
    qpci.pipelineStatistics = fragment ? VK_QUERY_PIPELINE_STATISTIC_FRAGMENT_SHADER_INVOCATIONS_BIT :
                                         VK_QUERY_PIPELINE_STATISTIC_VERTEX_SHADER_INVOCATIONS_BIT;
    VkQueryPool queries{};
    check(vkCreateQueryPool(device, &qpci, nullptr, &queries), "query-pool");
    VkCommandPoolCreateInfo cpci{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    cpci.queueFamilyIndex = family;
    VkCommandPool commands{};
    check(vkCreateCommandPool(device, &cpci, nullptr, &commands), "command-pool");
    VkCommandBufferAllocateInfo cbai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    cbai.commandPool = commands;
    cbai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    cbai.commandBufferCount = 1;
    VkCommandBuffer cmd{};
    check(vkAllocateCommandBuffers(device, &cbai, &cmd), "command-buffer");
    VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    check(vkBeginCommandBuffer(cmd, &begin), "begin");
    vkCmdResetQueryPool(cmd, queries, 0, 1);
    if (fragment) {
        VkImageMemoryBarrier barrier{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER};
        barrier.oldLayout = VK_IMAGE_LAYOUT_UNDEFINED;
        barrier.newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
        barrier.dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
        barrier.srcQueueFamilyIndex = barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        barrier.image = texture.image;
        barrier.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                             0, 0, nullptr, 0, nullptr, 1, &barrier);
        VkClearColorValue texel{};
        texel.float32[0] = 0.25f;
        texel.float32[1] = 0.5f;
        texel.float32[2] = 0.75f;
        texel.float32[3] = 1.0f;
        vkCmdClearColorImage(cmd, texture.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                             &texel, 1, &barrier.subresourceRange);
        barrier.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
        barrier.newLayout = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
        barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
        barrier.dstAccessMask = VK_ACCESS_SHADER_READ_BIT;
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT,
                             0, 0, nullptr, 0, nullptr, 1, &barrier);
    }
    VkRenderPassBeginInfo rpbegin{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
    rpbegin.renderPass = pass;
    rpbegin.framebuffer = fb;
    rpbegin.renderArea = scissor;
    vkCmdBeginRenderPass(cmd, &rpbegin, VK_SUBPASS_CONTENTS_INLINE);
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
    if (push) {
        phase("push-descriptor-template");
        push_template(cmd, update_template, layout, 0, payload.data());
    } else {
        vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, layout, 0, 1, &set, 0, nullptr);
    }
    const VkDeviceSize offset = 0;
    vkCmdBindVertexBuffers(cmd, 0, 1, &vbo.buffer, &offset);
    vkCmdBeginQuery(cmd, queries, 0, 0);
    vkCmdDraw(cmd, 3, 1, 0, 0);
    vkCmdEndQuery(cmd, queries, 0);
    vkCmdEndRenderPass(cmd);
    check(vkEndCommandBuffer(cmd), "end");
    VkFenceCreateInfo fci{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    VkFence fence{};
    check(vkCreateFence(device, &fci, nullptr, &fence), "fence");
    VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    submit.commandBufferCount = 1;
    submit.pCommandBuffers = &cmd;
    phase("submit");
    check(vkQueueSubmit(queue, 1, &submit, fence), "submit");
    check(vkWaitForFences(device, 1, &fence, VK_TRUE, 5000000000ULL), "fence-wait");
    phase("fence-complete");
    uint64_t invocations{};
    check(vkGetQueryPoolResults(device, queries, 0, 1, sizeof(invocations),
                                &invocations, sizeof(invocations), VK_QUERY_RESULT_64_BIT), "statistics");
    std::printf(fragment ? "FRAGMENT_PROBE_INVOCATIONS %llu\n" : "VERTEX_PROBE_INVOCATIONS %llu\n",
                static_cast<unsigned long long>(invocations));
    vkDestroyFence(device, fence, nullptr);
    vkDestroyCommandPool(device, commands, nullptr);
    vkDestroyQueryPool(device, queries, nullptr);
    vkDestroyPipeline(device, pipeline, nullptr);
    vkDestroyFramebuffer(device, fb, nullptr);
    vkDestroyRenderPass(device, pass, nullptr);
    vkDestroyShaderModule(device, module, nullptr);
    if (fragment) vkDestroyShaderModule(device, fs_module, nullptr);
    if (update_template) vkDestroyDescriptorUpdateTemplate(device, update_template, nullptr);
    vkDestroyPipelineLayout(device, layout, nullptr);
    if (pool) vkDestroyDescriptorPool(device, pool, nullptr);
    vkDestroyDescriptorSetLayout(device, dsl, nullptr);
    if (fragment) {
        vkDestroySampler(device, sampler, nullptr);
        for (const auto& im : {texture, target}) {
            vkDestroyImageView(device, im.view, nullptr);
            vkDestroyImage(device, im.image, nullptr);
            vkFreeMemory(device, im.memory, nullptr);
        }
    }
    for (const auto& b : {ubo, vbo}) {
        vkDestroyBuffer(device, b.buffer, nullptr);
        vkFreeMemory(device, b.memory, nullptr);
    }
    vkDestroyDevice(device, nullptr);
    vkDestroyInstance(instance, nullptr);
    if (invocations < (fragment ? 1U : 3U)) return 1;
    std::puts(fragment ? "FRAGMENT_PROBE_PASS synthetic_vertex_texture static_state" :
                         "VERTEX_PROBE_PASS synthetic_resources static_state raster_discard");
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "VERTEX_PROBE_ERROR %s\n", e.what());
    return 1;
}
