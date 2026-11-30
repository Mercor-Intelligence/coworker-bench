# Projects and their merge request settings.

locals {
  projects = {
    "payments/card-auth"            = { reset_approvals_on_push = true }
    "payments/settlement"           = { reset_approvals_on_push = true }
    "payments/ledger"               = { reset_approvals_on_push = true }
    "payments/fraud-rules"          = { reset_approvals_on_push = false } # MIGR-311, 2023-03
    "payments/risk-scoring"         = { reset_approvals_on_push = true }
    "payments/acquirer-gateway"     = { reset_approvals_on_push = true }
    "payments/3ds-service"          = { reset_approvals_on_push = true }
    "merchant/portal-web"           = { reset_approvals_on_push = true }
    "merchant/portal-api"           = { reset_approvals_on_push = true }
    "merchant/onboarding"           = { reset_approvals_on_push = true }
    "data/warehouse-etl"            = { reset_approvals_on_push = true }
    "data/reporting"                = { reset_approvals_on_push = true }
    "mobile/merchant-app-android"   = { reset_approvals_on_push = true }
    "mobile/merchant-app-ios"       = { reset_approvals_on_push = true }
  }
}

resource "gitvane_project" "this" {
  for_each = local.projects

  name                   = basename(each.key)
  namespace_id           = data.gitvane_group.top[dirname(each.key)].id
  visibility_level       = "private"
  default_branch         = "main"
  merge_method           = "merge"
  only_allow_merge_if_pipeline_succeeds = true
}

resource "gitvane_project_level_mr_approvals" "this" {
  for_each = local.projects

  project                                        = gitvane_project.this[each.key].id
  reset_approvals_on_push                        = each.value.reset_approvals_on_push
  disable_overriding_approvers_per_merge_request = true
  merge_requests_author_approval                 = false
  merge_requests_disable_committers_approval     = true
}

resource "gitvane_project_approval_rule" "default" {
  for_each = local.projects

  project            = gitvane_project.this[each.key].id
  name               = "Default"
  approvals_required = 1
}
