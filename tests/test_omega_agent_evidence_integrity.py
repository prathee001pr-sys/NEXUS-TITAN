"""Research-only validation: no market or order authority."""
import pytest
from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine, StrategyEvidenceRegistry
from nexus_titan.self_improvement.agents import SelfAnalysisAgent, EvolutionAgentContext

@pytest.mark.parametrize('field,value', [('total_trades', 30.9), ('total_trades', True), ('total_trades','40'), ('total_trades',-1), ('strategy', 42), ('strategy',' '), ('return_pct','2'), ('return_pct', True), ('max_drawdown_pct', False)])
def test_cycle_rejects_coercion_atomically(tmp_path, field, value):
    registry=StrategyEvidenceRegistry(tmp_path/'memory.db')
    good={'strategy':'ema','total_trades':40,'return_pct':2,'max_drawdown_pct':1}
    bad=dict(good, strategy='sma'); bad[field]=value
    with pytest.raises(ValueError):
        registry.record_cycle('RANGING',[{'close':100}], [good,bad])
    assert registry.recommend('RANGING').status=='NO_RECOMMENDATION'
    with registry._connect() as db:
        assert db.execute('SELECT COUNT(*) FROM strategy_regime_evidence').fetchone()[0]==0

@pytest.mark.parametrize('field,value',[('observations',-1),('observations',0),('observations',1.5),('net_return_pct','broken'),('max_drawdown_pct',-1),('sharpe_ratio','broken')])
def test_corrupt_row_cannot_hide_in_valid_aggregate(tmp_path,field,value):
    registry=StrategyEvidenceRegistry(tmp_path/'memory.db')
    registry.record('ema','RANGING',40,2,2,1,'manual')
    bad=registry.record('ema','RANGING',40,2,2,1,'manual')
    registry.record('sma','RANGING',40,1,1,1,'manual')
    with registry._connect() as db:
        db.execute(f'UPDATE strategy_regime_evidence SET {field}=? WHERE observation_id=?',(value,bad.observation_id))
    assert registry.recommend('RANGING').strategy_key=='sma'

@pytest.mark.parametrize('field,value',[('total_trades',30.9),('total_trades',True),('profit_factor',float('nan')),('profit_factor',-1),('max_drawdown_pct',-1),('expectancy','2'),('alpha_pct',float('inf'))])
def test_self_analysis_rejects_invalid_metrics(tmp_path,field,value):
    engine=TitanEvolveEngine(LearningStore(tmp_path/'memory.db'))
    metrics={'total_trades':40,'profit_factor':2,'max_drawdown_pct':2,'expectancy':1,'alpha_pct':1};metrics[field]=value
    with pytest.raises(ValueError):
        SelfAnalysisAgent().run(EvolutionAgentContext(engine,{'performance_metrics':metrics},tmp_path))

def test_non_mapping_leaderboard_row_is_not_silently_dropped(tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/'memory.db'))
    context=EvolutionAgentContext(engine,{'performance_metrics':{'total_trades':40},'candles':[{'close':100+i} for i in range(21)],'strategy_leaderboard':[{'strategy':'ema','total_trades':40},None]},tmp_path)
    with pytest.raises(ValueError):
        SelfAnalysisAgent().run(context)
    assert StrategyEvidenceRegistry(engine.store.db_path).recommend('TRENDING_UP').status=='NO_RECOMMENDATION'
