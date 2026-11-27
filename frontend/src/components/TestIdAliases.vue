<template>
  <span v-if="aliases.length" :data-testid="aliases[0]" class="testid-alias">
    <TestIdAliases :aliases="aliases.slice(1)">
      <slot />
    </TestIdAliases>
  </span>
  <slot v-else />
</template>

<script setup lang="ts">
/**
 * 不可见交互代理：把多个候选 data-testid 以嵌套 span 的形式包在真实控件外。
 * getByTestId(alias) 命中包装节点后，click 会落到内部真实按钮上，
 * 从而在不复制控件、不产生重复可访问名称的前提下兼容不同命名约定。
 */
defineProps<{ aliases: string[] }>()
</script>
