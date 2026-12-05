// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only differential witness: the exact captured vertex shader, but
// deliberately synthetic resources and static state. Not a game replay.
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
    if (argc != 2) return 2;
    std::ifstream in(argv[1], std::ios::binary | std::ios::ate);
    if (!in) return 2;
    const auto length = in.tellg();
    if (length < 20 || length > 1024*1024 || length % 4) return 2;
    std::vector<uint32_t> words(static_cast<size_t>(length) / 4);
    in.seekg(0);
    if (!in.read(reinterpret_cast<char*>(words.data()), length) ||
        words[0] != 0x07230203U) return 2;

    VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.pApplicationName = "Encore vertex-only witness";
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
    VkPhysicalDeviceFloatControlsProperties float_controls{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FLOAT_CONTROLS_PROPERTIES};
    VkPhysicalDeviceProperties2 props{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
    props.pNext = &float_controls;
    vkGetPhysicalDeviceProperties2(physical, &props);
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
    VkDeviceCreateInfo dci{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dci.pNext = &enabled12;
    dci.queueCreateInfoCount = 1;
    dci.pQueueCreateInfos = &qci;
    dci.pEnabledFeatures = &enabled;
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
    VkDescriptorSetLayoutBinding ubo_binding{0, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1, VK_SHADER_STAGE_VERTEX_BIT, nullptr};
    VkDescriptorSetLayoutCreateInfo dlci{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    dlci.bindingCount = 1;
    dlci.pBindings = &ubo_binding;
    VkDescriptorSetLayout dsl{};
    check(vkCreateDescriptorSetLayout(device, &dlci, nullptr, &dsl), "descriptor-layout");
    VkDescriptorPoolSize ps{VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1};
    VkDescriptorPoolCreateInfo dpci{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
    dpci.maxSets = 1;
    dpci.poolSizeCount = 1;
    dpci.pPoolSizes = &ps;
    VkDescriptorPool pool{};
    check(vkCreateDescriptorPool(device, &dpci, nullptr, &pool), "descriptor-pool");
    VkDescriptorSetAllocateInfo dsai{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
    dsai.descriptorPool = pool;
    dsai.descriptorSetCount = 1;
    dsai.pSetLayouts = &dsl;
    VkDescriptorSet set{};
    check(vkAllocateDescriptorSets(device, &dsai, &set), "descriptor-set");
    VkDescriptorBufferInfo bi{ubo.buffer, 0, sizeof(uniforms)};
    VkWriteDescriptorSet write{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET};
    write.dstSet = set;
    write.descriptorCount = 1;
    write.descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;
    write.pBufferInfo = &bi;
    vkUpdateDescriptorSets(device, 1, &write, 0, nullptr);
    VkPipelineLayoutCreateInfo plci{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    plci.setLayoutCount = 1;
    plci.pSetLayouts = &dsl;
    VkPipelineLayout layout{};
    check(vkCreatePipelineLayout(device, &plci, nullptr, &layout), "pipeline-layout");
    VkShaderModuleCreateInfo smci{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    smci.codeSize = words.size()*sizeof(uint32_t);
    smci.pCode = words.data();
    VkShaderModule module{};
    check(vkCreateShaderModule(device, &smci, nullptr, &module), "shader-module");
    VkSubpassDescription subpass{};
    subpass.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
    VkRenderPassCreateInfo rpci{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
    rpci.subpassCount = 1;
    rpci.pSubpasses = &subpass;
    VkRenderPass pass{};
    check(vkCreateRenderPass(device, &rpci, nullptr, &pass), "render-pass");
    VkFramebufferCreateInfo fbci{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
    fbci.renderPass = pass;
    fbci.width = fbci.height = fbci.layers = 1;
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
    const VkViewport viewport{0,0,1,1,0,1};
    const VkRect2D scissor{{0,0},{1,1}};
    VkPipelineViewportStateCreateInfo vp{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    vp.viewportCount = vp.scissorCount = 1;
    vp.pViewports = &viewport;
    vp.pScissors = &scissor;
    VkPipelineRasterizationStateCreateInfo rs{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    rs.rasterizerDiscardEnable = VK_TRUE;
    rs.polygonMode = VK_POLYGON_MODE_FILL;
    rs.cullMode = VK_CULL_MODE_NONE;
    rs.frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE;
    rs.lineWidth = 1;
    VkGraphicsPipelineCreateInfo gp{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
    gp.stageCount = 1;
    gp.pStages = &vs;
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
    qpci.pipelineStatistics = VK_QUERY_PIPELINE_STATISTIC_VERTEX_SHADER_INVOCATIONS_BIT;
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
    VkRenderPassBeginInfo rpbegin{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
    rpbegin.renderPass = pass;
    rpbegin.framebuffer = fb;
    rpbegin.renderArea = scissor;
    vkCmdBeginRenderPass(cmd, &rpbegin, VK_SUBPASS_CONTENTS_INLINE);
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
    vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, layout, 0, 1, &set, 0, nullptr);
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
    std::printf("VERTEX_PROBE_INVOCATIONS %llu\n", static_cast<unsigned long long>(invocations));
    vkDestroyFence(device, fence, nullptr);
    vkDestroyCommandPool(device, commands, nullptr);
    vkDestroyQueryPool(device, queries, nullptr);
    vkDestroyPipeline(device, pipeline, nullptr);
    vkDestroyFramebuffer(device, fb, nullptr);
    vkDestroyRenderPass(device, pass, nullptr);
    vkDestroyShaderModule(device, module, nullptr);
    vkDestroyPipelineLayout(device, layout, nullptr);
    vkDestroyDescriptorPool(device, pool, nullptr);
    vkDestroyDescriptorSetLayout(device, dsl, nullptr);
    for (const auto& b : {ubo, vbo}) {
        vkDestroyBuffer(device, b.buffer, nullptr);
        vkFreeMemory(device, b.memory, nullptr);
    }
    vkDestroyDevice(device, nullptr);
    vkDestroyInstance(instance, nullptr);
    if (invocations < 3) return 1;
    std::puts("VERTEX_PROBE_PASS synthetic_resources static_state raster_discard");
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "VERTEX_PROBE_ERROR %s\n", e.what());
    return 1;
}
