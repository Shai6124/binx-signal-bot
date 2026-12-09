"""Optional extra strategies.

These modules existed in the original project but were never called.  They are
wired into the signal pipeline through the ``EXTRA_STRATEGIES`` environment
variable.  They are disabled by default because they are simpler and noisier
than the SMC/indicator combo; enable one or two after forward-testing.

Example:
    EXTRA_STRATEGIES=bos_fvg,bb_squeeze
"""

from strategies.bb_squeeze import BBSqueezeStrategy
from strategies.bos_fvg import BOSFVGStrategy
from strategies.clean_trend import CleanTrendStrategy
from strategies.range_breakout import RangeBreakoutStrategy
from strategies.rsi2_pullback import RSI2PullbackStrategy
from strategies.rsi_divergence import RSIDivergenceStrategy
from strategies.sfp_ob import SFPOrderBlockStrategy
from strategies.supertrend_ema import SuperTrendEMAStrategy
from strategies.trio_sniper import TrioSniperStrategy
from strategies.volume_climax import VolumeClimaxStrategy
from strategies.vwap_reversion import VWAPReversionStrategy

EXTRA_STRATEGIES_MAP = {
    "vwap_reversion": VWAPReversionStrategy,
    "volume_climax": VolumeClimaxStrategy,
    "bos_fvg": BOSFVGStrategy,
    "bb_squeeze": BBSqueezeStrategy,
    "range_breakout": RangeBreakoutStrategy,
    "sfp_ob": SFPOrderBlockStrategy,
    "supertrend_ema": SuperTrendEMAStrategy,
    "rsi_divergence": RSIDivergenceStrategy,
    "trio_sniper": TrioSniperStrategy,
    "clean_trend": CleanTrendStrategy,
    "rsi2_pullback": RSI2PullbackStrategy,
}
