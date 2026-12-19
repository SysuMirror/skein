<script setup lang="ts">
const STEPS = [
  {
    title: "你说要做的事",
    text: "在对话里说清要做什么、怎么算做完；也可以直接新建一个工作项。",
  },
  {
    title: "Router 接活、拆活、出方案",
    text: "这件事够复杂时，员工先调研并交回一份方案；你批准、退回修改或拒绝。",
  },
  {
    title: "员工在隔离 worktree 里干活",
    text: "同一个工作项绑定同一个员工会话；提交前跑验证命令，结果随提交一起交给你。",
  },
  {
    title: "你验收",
    text: "通过、驳回或退回修改。通过只记录结论，分支仍由你合并；Skein 从不自动合入。",
  },
];
</script>

<template>
  <section class="page about">
    <header class="page-head">
      <div>
        <h1>雁阵 · Super Agent 控制面</h1>
        <p class="page-sub">
          把一件事交给经理，方案、实施与验收都留下记录。甲方是你，经理是 Router，员工是隔离 worktree
          里的编码 agent。
        </p>
      </div>
    </header>

    <ol class="steps">
      <li v-for="(step, index) in STEPS" :key="step.title" class="card step">
        <span class="step__num mono">0{{ index + 1 }}</span>
        <div>
          <h3>{{ step.title }}</h3>
          <p>{{ step.text }}</p>
        </div>
      </li>
    </ol>

    <div class="card guarantees">
      <h2>承诺</h2>
      <ul>
        <li><b>人审是硬闸。</b>方案决定、提交验收与对话只对已登录的人开放；机器令牌做不了这些事。</li>
        <li><b>不自动合入。</b>通过验收只记录结论并释放 worktree，分支留给你合并。</li>
        <li><b>有预算的自主。</b>每个客户请求最多支付 6 次自动启动；用完会停下来向你汇报并请你决定。</li>
        <li><b>失败向上反馈。</b>员工出错时会说清原因与连续失败次数，由经理决定重派、升级还是停止。</li>
        <li><b>本地执行是信任边界。</b>本地 worktree 员工不做沙箱承诺：只指向你信任的仓库。</li>
      </ul>
    </div>

    <p class="about__foot">
      <router-link to="/chat">回到对话 →</router-link>
    </p>
  </section>
</template>

<style scoped>
.about {
  max-width: 880px;
}

.steps {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.step {
  display: flex;
  gap: 14px;
  padding: 14px 16px;
}

.step__num {
  flex: 0 0 auto;
  color: var(--accent);
  font-size: 13px;
  font-weight: 700;
  padding-top: 1px;
}

.step h3 {
  margin: 0 0 4px;
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
}

.step p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.guarantees {
  padding: 16px 18px;
}

.guarantees h2 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 15px;
  font-weight: 650;
}

.guarantees ul {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 0;
  padding-left: 18px;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}

.about__foot {
  margin: 0;
  font-size: 13px;
}
</style>
