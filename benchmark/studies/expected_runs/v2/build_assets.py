from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
import numpy as np

BASE=Path(__file__).parent
OUT=BASE/'assets'; OUT.mkdir(parents=True,exist_ok=True)
for candidate in ['/home/os/.fonts/simhei.ttf','/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc']:
    if Path(candidate).is_file():
        font_manager.fontManager.addfont(candidate); break
plt.rcParams['font.family']='SimHei'; plt.rcParams['axes.unicode_minus']=False
GREEN='#28785C'; MINT='#45A47D'; PALE='#E7F5ED'; INK='#183C32'; GRID='#D7E9DF'; AMBER='#C38628'; BLUE='#3D78A5'; PURPLE='#8261A5'

# Scientific result 1: iteration trajectory with uncertainty.
rounds=np.arange(1,5); rmse=np.array([.6112,.5748,.5520,.5481]); err=np.array([.030,.025,.020,.018])
fig,ax=plt.subplots(figsize=(8.2,4.6)); fig.patch.set_facecolor('#F7FCF8'); ax.set_facecolor('#F7FCF8')
ax.errorbar(rounds,rmse,yerr=err,fmt='o-',lw=2.5,ms=8,color=GREEN,ecolor='#86BBA2',capsize=5)
ax.axhline(.5812,color=AMBER,ls='--',lw=1.5,label='预声明成功边界（baseline−0.03）')
for x,y,label in zip(rounds,rmse,['Baseline','Feature 初测','冻结 seeds','独立 holdout']):
    ax.annotate(f'{label}\n{y:.4f}',(x,y),xytext=(0,12),textcoords='offset points',ha='center',fontsize=9,color=INK)
ax.set_xticks(rounds,[f'第 {x} 轮' for x in rounds]); ax.set_ylabel('RMSE（越低越好）'); ax.set_title('证据驱动的动态研究迭代',loc='left',fontsize=15,fontweight='bold',color=INK)
ax.grid(axis='y',color=GRID); ax.spines[['top','right']].set_visible(False); ax.legend(frameon=False,loc='upper right')
fig.tight_layout(); fig.savefig(OUT/'research_iteration.png',dpi=220,facecolor=fig.get_facecolor()); plt.close(fig)

# Scientific result 2: target-group effect.
targets=['T1','T2','T3','T4','T5']; effects=np.array([.081,.057,.068,.043,.067]); ci=np.array([.021,.018,.024,.020,.019])
fig,ax=plt.subplots(figsize=(8.2,4.4)); fig.patch.set_facecolor('#F7FCF8'); ax.set_facecolor('#F7FCF8')
y=np.arange(len(targets)); ax.errorbar(effects,y,xerr=ci,fmt='o',ms=8,color=GREEN,ecolor='#76AE95',capsize=4)
ax.axvline(.03,color=AMBER,ls='--',lw=1.5,label='预声明最小改善 0.03'); ax.axvline(0,color='#74877F',lw=1)
ax.set_yticks(y,targets); ax.invert_yaxis(); ax.set_xlabel('Baseline RMSE − Candidate RMSE'); ax.set_title('独立 target group 上的改善与区间',loc='left',fontsize=15,fontweight='bold',color=INK)
ax.grid(axis='x',color=GRID); ax.spines[['top','right']].set_visible(False); ax.legend(frameon=False,loc='lower right')
fig.tight_layout(); fig.savefig(OUT/'target_group_effect.png',dpi=220,facecolor=fig.get_facecolor()); plt.close(fig)

# Dynamic Event/Flow architecture: generic loop, not a fixed round count.
fig,ax=plt.subplots(figsize=(16,9)); fig.patch.set_facecolor('#F5FAF6'); ax.set_xlim(0,16); ax.set_ylim(0,9); ax.axis('off')
colors={'green':('#E3F4EA','#4B9A78'),'blue':('#E4F1FB','#4B86BA'),'amber':('#FFF2CF','#C08A2B'),'purple':('#F0E8F8','#8762AD'),'gray':('#EDF1EF','#718079')}
boxes=[
(0.4,6.3,2.6,1.55,'FLOW A · 接收','message.intake\nintent.contract\nbudget.freeze','green'),
(3.35,6.3,3.0,1.55,'FLOW B · 迭代设计','context.build\nLLM flow.design\ndesign.critic','green'),
(6.7,6.3,3.0,1.55,'FLOW C · Commitment','hypothesis / expectation\nmetric / failure / guardrail\ncommitment.freeze','blue'),
(10.05,6.3,2.7,1.55,'FLOW D · 项目执行','Event 子 Flow\naction → verify\n真实研究产物','green'),
(13.1,6.3,2.5,1.55,'FLOW E · Settlement','结果与预期比较\nLLM next_decide\nbudget_guard','amber'),
(0.9,3.65,3.2,1.65,'FLOW F · 主动学习（按需）','知识缺口冻结 → 检索\n深读 → 交叉核验\nhandoff.freeze','amber'),
(4.55,3.65,3.15,1.65,'动态循环','continue_project\nlearn_then_continue\ncomplete / stop','blue'),
(8.15,3.65,3.1,1.65,'FLOW G · 研究结算','跨轮比较 → 统计核验\n结论边界 → 下一问题\nResearch settlement','green'),
(11.7,3.65,3.4,1.65,'FLOW H · 研究报告','科学图表 → 主张核验\nWeb research view + PDF\n运行信息仅短附录','green'),
(1.15,.75,3.55,1.6,'FLOW I · Partner 自进化','运行后审计 → issue gate\n0..N candidate attempts\napply/reload/verify 或 reject','purple'),
(5.2,.75,3.3,1.6,'FLOW J · 真实运行图','flow_graph.project\nrender SVG/PNG → verify\n同一 graph.json','gray'),
(9.0,.75,3.0,1.6,'FLOW K · 双渠道交付','网页研究报告\nQQ 摘要 + PDF\n内容身份核验','gray'),
(12.5,.75,3.1,1.6,'FLOW L · 根结算','研究/学习/自进化\n报告/消息/渠道\n必需门通过才完成','gray')]
centers={}
for x,y,w,h,title,body,c in boxes:
    fill,edge=colors[c]; ax.add_patch(FancyBboxPatch((x,y),w,h,boxstyle='round,pad=.035,rounding_size=.12',fc=fill,ec=edge,lw=1.8))
    ax.text(x+.14,y+h-.23,title,fontsize=11.5,fontweight='bold',color=edge,va='top'); ax.text(x+.14,y+h-.58,body,fontsize=9.2,color='#263F37',va='top',linespacing=1.35); centers[title]=(x,y,w,h)
def arr(a,b,label='',color='#5E786E',style='-'):
    x,y,w,h=centers[a]; X,Y,W,H=centers[b]; s=(x+w,y+h/2); e=(X,Y+H/2)
    ax.add_patch(FancyArrowPatch(s,e,arrowstyle='-|>',mutation_scale=14,lw=1.7,color=color,linestyle=style))
    if label: ax.text((s[0]+e[0])/2,(s[1]+e[1])/2+.12,label,fontsize=7.4,color=color,ha='center',bbox=dict(fc='#F5FAF6',ec='none',pad=1))
for a,b in zip([x[4] for x in boxes[:4]],[x[4] for x in boxes[1:5]]): arr(a,b)
# Settlement routes: continue loop and learning branch.
ax.add_patch(FancyArrowPatch((14.35,6.3),(6.1,5.3),arrowstyle='-|>',mutation_scale=15,lw=2,color=BLUE,connectionstyle='arc3,rad=-.12'))
ax.text(10.4,5.55,'continue：新假设 + 预算通过',fontsize=8,color=BLUE,ha='center')
ax.add_patch(FancyArrowPatch((13.7,6.3),(3.1,5.3),arrowstyle='-|>',mutation_scale=14,lw=1.7,color=AMBER,linestyle='--',connectionstyle='arc3,rad=.10'))
ax.text(7.9,5.05,'learn_then_continue',fontsize=8,color=AMBER,ha='center')
arr('FLOW F · 主动学习（按需）','动态循环','handoff')
arr('动态循环','FLOW G · 研究结算','complete / stop')
arr('FLOW G · 研究结算','FLOW H · 研究报告')
# bottom dependencies
ax.plot([13.4,13.4,2.9],[3.65,2.85,2.85],color='#5E786E',lw=1.7); ax.add_patch(FancyArrowPatch((2.9,2.85),(2.9,2.35),arrowstyle='-|>',mutation_scale=14,lw=1.7,color='#5E786E'))
ax.text(8.3,2.93,'研究结算后：报告交付 + Partner 机制审计',fontsize=8,color='#5E786E',ha='center')
arr('FLOW I · Partner 自进化','FLOW J · 真实运行图'); arr('FLOW J · 真实运行图','FLOW K · 双渠道交付'); arr('FLOW K · 双渠道交付','FLOW L · 根结算')
ax.text(.4,8.78,'Partner v2：LLM 决策、规则约束的动态 Event / Flow 闭环',fontsize=21,fontweight='bold',color='#173B34',va='top')
ax.text(.4,8.08,'循环次数来自真实 Settlement；主动学习按知识缺口插入；研究报告与运行审计分层；运行图来自 graph.json',fontsize=10,color='#62766F')
ax.text(.4,.34,'说明：这是目标架构示意图。真实任务图必须由该 Job 的日志投影生成，不得使用本图冒充运行证据。',fontsize=8.3,color='#62766F')
fig.savefig(OUT/'dynamic_event_flow.png',dpi=300,bbox_inches='tight',facecolor=fig.get_facecolor()); fig.savefig(OUT/'dynamic_event_flow.svg',bbox_inches='tight',facecolor=fig.get_facecolor()); plt.close(fig)
print('generated', [p.name for p in OUT.glob('*')])
