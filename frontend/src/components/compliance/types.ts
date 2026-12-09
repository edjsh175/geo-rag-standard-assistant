import type { ComplianceLayerRole } from '../../gis/complianceLayerPresets';

export type { ComplianceLayerRole };

export type WorkspaceMode = 'knowledge' | 'compliance';

export type ComplianceVerdict = 'COMPLIANT' | 'CONFLICT' | 'INSUFFICIENT_EVIDENCE';

export type ConstraintRigidity = 'HARD_VETO' | 'DEDUCTIBLE_SETBACK' | 'ADVISORY';

export interface ComplianceRuleEvidence {
  evidenceId: string;
  citationId?: string;
  documentId?: string;
  standardCode?: string;
  standardTitle: string;
  regionScope: string;
  clauseSummary: string;
  parameterName: string;
  parameterValueM?: number;
}

export interface ComplianceConstraintBreakdown {
  label: string;
  bufferDistanceM?: number;
  overlapAreaM2: number;
  overlapRatioPct?: number;
  sourceEvidenceId?: string;
  rigidity?: ConstraintRigidity;
}

export interface ComplianceSpatialMetrics {
  siteAreaM2: number;
  bufferDistanceM?: number;
  bufferDistancesM?: number[];
  overlapAreaM2: number;
  overlapRatioPct: number;
  netUsableAreaM2: number;
  crsNote: string;
  boundaryBasisNote?: string;
  constraintBreakdowns?: ComplianceConstraintBreakdown[];
}

export interface ComplianceLayerBinding {
  role: ComplianceLayerRole;
  label: string;
  layerRef?: string;
  visible: boolean;
  accentHex: string;
  featureCount?: number;
}

export type ComplianceStepKey = 'rules' | 'baseline' | 'spatial' | 'render';

export type ComplianceStepState = 'pending' | 'running' | 'completed' | 'failed';

export interface ComplianceStepStatus {
  key: ComplianceStepKey;
  label: string;
  status: ComplianceStepState;
  detail?: string;
}

export interface ComplianceReviewPanelModel {
  turnId: string;
  verdict: ComplianceVerdict;
  verdictReason: string;
  rigidityTier?: ConstraintRigidity;
  hardVetoReasons?: string[];
  activeRegionName?: string;
  hasActivity: boolean;
  steps: ComplianceStepStatus[];
  rules: ComplianceRuleEvidence[];
  metrics: ComplianceSpatialMetrics | null;
  layers: ComplianceLayerBinding[];
  missingEvidenceNotes: string[];
}
