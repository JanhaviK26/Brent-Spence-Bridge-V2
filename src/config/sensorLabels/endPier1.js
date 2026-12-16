/**
 * End Pier 1 — display names 1–12 for Strain(1)–Strain(12) (dataaaa1.csv).
 * Keys (left) stay as API IDs; only edit values if you want different labels.
 */
import { buildNumberedStrainLabels } from '../../utils/sensorDisplayName';

export const SENSOR_LABELS = buildNumberedStrainLabels(12);
