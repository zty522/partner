from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from matplotlib import font_manager
font_manager.fontManager.addfont('/home/os/.fonts/simhei.ttf')
plt.rcParams['font.family']='SimHei'; plt.rcParams['axes.unicode_minus']=False
fig,ax=plt.subplots(figsize=(16,9)); fig.patch.set_facecolor('#F5FAF6'); ax.set_xlim(0,16); ax.set_ylim(0,9); ax.axis('off')
colors={'green':('#E3F4EA','#4B9A78'),'blue':('#E4F1FB','#4B86BA'),'amber':('#FFF2CF','#C08A2B'),'purple':('#F0E8F8','#8762AD'),'gray':('#EDF1EF','#718079')}
boxes=[
(0.35,6.25,3.0,1.75,'FLOW 1 · 接收与意图','① message.intake_record\n② intent.contract_propose\n③ intent.contract_critic\n[消息] MSG 01 · 已接收','green'),
(3.65,6.25,3.55,1.75,'FLOW 2 · 规划与承诺','flow.plan_propose → compile\nJev + latent forecast (shadow)\ncommitment.freeze\n[消息] MSG 02 · 计划冻结','green'),
(7.55,6.25,3.55,1.75,'FLOW 3A · 项目第一轮','ROUND 1: recall → inspect → plan\naction.execute(baseline) → verify\nround.settlement\n[消息] MSG 03–04 · baseline/路由','green'),
(11.45,6.25,4.05,1.75,'FLOW 3B · 主动学习','question → source plan → retrieve\ndeep read → cross-check → adoption\nhandoff.freeze → 下游消费\n[消息] MSG 05 · handoff','amber'),
(0.35,3.55,3.75,1.75,'FLOW 3C · 项目第二轮','ROUND 2: design from receipts\nplan(consumes handoff) → candidate\nparity/leakage verify → settlement\n[消息] MSG 06–07 · 设计/实测','green'),
(4.45,3.55,4.15,1.75,'FLOW 4 · 隔离 Benchmark','protocol/run.freeze（先于结果）\nisolated arms + checkpoints\nmetric + bootstrap CI + guardrails\nbenchmark.settlement · MSG 08–09','blue'),
(8.95,3.55,2.9,1.75,'FLOW 5 · 证据记忆','lesson → growth → habit\ncandidate knowledge\nsource + scope + hash\nmemory.seal','green'),
(12.2,3.55,3.3,1.75,'FLOW 6 · Partner 自进化','audit → issue gate → tests.freeze\nbaseline → attempt 1 → diagnose → attempt 2\napply/reload/verify/rollback → settlement\n[消息] MSG 10–13 · 两次尝试','purple'),
(0.35,0.65,4.25,1.75,'FLOW 7 · 最终报告','sources → outline → figures → draft\nclaim.verify → PDF.render\nPDF.quality_review\n[消息] MSG 14 · 报告就绪','green'),
(5.0,0.65,4.2,1.75,'FLOW 8 · 双渠道交付','message.compose → critic\nWeb projection + receipt\nQQ text/PDF platform ACK\nSHA-256 identity check','gray'),
(9.6,0.65,5.9,1.75,'FLOW 9 · 确定性验收与根结算','P0/P1 checklist：actual + evidence\n项目/学习/benchmark/自进化/消息/PDF/渠道\nroot.settlement：必需失败=0 才 completed\n[消息] MSG 15 · 全链终态','gray')]
centers={}
for x,y,w,h,title,body,c in boxes:
 fill,edge=colors[c]; box=FancyBboxPatch((x,y),w,h,boxstyle='round,pad=.035,rounding_size=.12',fc=fill,ec=edge,lw=1.8)
 ax.add_patch(box); ax.text(x+.16,y+h-.25,title,fontsize=12,fontweight='bold',color=edge,va='top')
 ax.text(x+.16,y+h-.60,body,fontsize=9.3,color='#243C34',va='top',linespacing=1.35)
 centers[title]=(x,y,w,h)
def arrow(a,b,label='',dashed=False,color='#58766A',rad=0):
 x,y,w,h=centers[a]; X,Y,W,H=centers[b]; start=(x+w,y+h/2); end=(X,Y+H/2)
 ar=FancyArrowPatch(start,end,arrowstyle='-|>',mutation_scale=15,lw=1.7,linestyle='--' if dashed else '-',color=color,connectionstyle=f'arc3,rad={rad}')
 ax.add_patch(ar)
 if label: ax.text((start[0]+end[0])/2,(start[1]+end[1])/2+.12,label,fontsize=7.5,color=color,ha='center',bbox=dict(fc='#F5FAF6',ec='none',pad=1))
arrow('FLOW 1 · 接收与意图','FLOW 2 · 规划与承诺')
arrow('FLOW 2 · 规划与承诺','FLOW 3A · 项目第一轮')
arrow('FLOW 3A · 项目第一轮','FLOW 3B · 主动学习','知识缺口')
# wrap row connections custom
ax.plot([13.45,13.45,2.2],[6.25,5.72,5.72],color='#58766A',lw=1.7)
ax.add_patch(FancyArrowPatch((2.2,5.72),(2.2,5.30),arrowstyle='-|>',mutation_scale=15,lw=1.7,color='#58766A'))
ax.text(7.7,5.80,'handoff → 第二轮设计',fontsize=8,color='#58766A',ha='center')
arrow('FLOW 3C · 项目第二轮','FLOW 4 · 隔离 Benchmark')
arrow('FLOW 4 · 隔离 Benchmark','FLOW 5 · 证据记忆')
arrow('FLOW 5 · 证据记忆','FLOW 6 · Partner 自进化')
ax.plot([13.85,13.85,2.4],[3.55,2.83,2.83],color='#58766A',lw=1.7)
ax.add_patch(FancyArrowPatch((2.4,2.83),(2.4,2.40),arrowstyle='-|>',mutation_scale=15,lw=1.7,color='#58766A'))
ax.text(8.1,2.91,'进化结算 → 最终报告',fontsize=8,color='#58766A',ha='center')
arrow('FLOW 7 · 最终报告','FLOW 8 · 双渠道交付')
arrow('FLOW 8 · 双渠道交付','FLOW 9 · 确定性验收与根结算')
# protocol freeze branch and evidence loops
ax.add_patch(FancyArrowPatch((5.4,6.25),(6.5,5.30),arrowstyle='-|>',mutation_scale=14,lw=1.5,linestyle='--',color='#4B86BA',connectionstyle='arc3,rad=-.2'))
ax.text(5.4,5.75,'提前冻结 benchmark 协议',fontsize=7.5,color='#4B86BA')
ax.add_patch(FancyArrowPatch((6.5,3.55),(2.3,5.30),arrowstyle='-|>',mutation_scale=14,lw=1.5,linestyle='--',color='#C08A2B',connectionstyle='arc3,rad=-.25'))
ax.text(4.4,4.95,'Settlement 证据反馈到下一轮',fontsize=7.5,color='#A87520',ha='center')
# title + legend
ax.text(.35,8.68,'Partner Core v1：一条消息触发的完整 Event / Flow 运行闭环',fontsize=21,fontweight='bold',color='#173B34',va='top')
ax.text(.35,8.31,'实线＝执行依赖　虚线＝协议/证据反馈　[消息]＝standard 模式用户消息里程碑',fontsize=10,color='#62766F',va='top')
legend=[('业务/项目','green'),('主动学习','amber'),('Benchmark','blue'),('Partner 自进化','purple'),('交付/验收','gray')]
x=.35
for label,c in legend:
 fill,edge=colors[c]; ax.add_patch(FancyBboxPatch((x,.20),.24,.14,boxstyle='round,pad=.02',fc=fill,ec=edge,lw=1)); ax.text(x+.31,.27,label,fontsize=8.5,va='center',color='#455C54'); x+=1.65
out=Path(__file__).parent/'assets/complete_event_flow'
fig.savefig(str(out)+'.png',dpi=300,bbox_inches='tight',facecolor=fig.get_facecolor())
fig.savefig(str(out)+'.svg',bbox_inches='tight',facecolor=fig.get_facecolor())
