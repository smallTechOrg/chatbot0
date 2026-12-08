# chatbot0

## Infrastructure: only through the IaC repo

All cloud infrastructure (buckets, IAM bindings, service accounts, secrets, scheduler jobs, services) is
defined in [smallTechOrg/infra](https://github.com/smallTechOrg/infra) (Terraform/OpenTofu). Do not create or
change cloud resources with `gcloud`, the console or this repo's workflows. If a change here needs a resource,
open the infra PR first and link it from the chatbot0 PR.
