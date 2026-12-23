"""Service portable backup disclosure bound to a complete exact custody proof.

This classification is not permission to copy, reset, or reopen a backup.
No Service routes or mutation are enabled by this module.
"""
from .data_reset_fence import RecoveryRequired
from .data_reset import StalePlan
from .reset_backup_logical import _review_reset_backup_targets
from .service_reset_transaction import ServiceTransactionProof, decode_transaction_proof

def review_service_backup_coverage(proof):
    if type(proof) is not ServiceTransactionProof:
        raise RecoveryRequired()
    try:
        if (proof.plan.scope!="service" or
            decode_transaction_proof(proof.bytes(),proof.plan.root,proof.intent,proof.seal)!=proof):
            raise RecoveryRequired()
        return _review_reset_backup_targets(proof.plan,additional_credentials=proof.service_refs)
    except (StalePlan,ValueError,TypeError):
        raise RecoveryRequired() from None


def bind_service_backup_review(proof,*,destination,destination_identity,snapshot_id,partial_acknowledged):
    """Create typed metadata for an independently verified external native target.

    This function does not inspect paths or grant filesystem permission. A
    native caller must prove the destination and hold its identity separately.
    """
    from pathlib import PureWindowsPath
    from re import fullmatch
    from .service_reset_seal import _identity
    from .windows_reset_backup import WindowsResetBackupReview
    coverage=review_service_backup_coverage(proof)
    if (not coverage.selected or partial_acknowledged is not True or
        type(destination) is not str or type(snapshot_id) is not str or
        not fullmatch(r"[0-9a-f]{32}",snapshot_id)):
        raise RecoveryRequired()
    path=PureWindowsPath(destination)
    if (str(path)!=destination or not fullmatch(r"[A-Za-z]:",path.drive)
        or not path.is_absolute() or len(path.parts)<2 or len(destination)>1024
        or any(part in (".","..") or part.endswith((" ",".")) or
               any(ord(c)<32 or c in '<>:"|?*' for c in part) for part in path.parts[1:])):
        raise RecoveryRequired()
    try:
        destination_id=_identity(destination_identity)
    except (ValueError,TypeError,StalePlan):
        raise RecoveryRequired() from None
    occupied={ident for _,ident,_ in proof.custody.directory_proofs}
    occupied.update(row[2][0] for row in proof.custody.file_proofs)
    if destination_id in occupied:
        raise RecoveryRequired()
    return WindowsResetBackupReview(proof.plan.signature,proof.seal.administrator_sid,
        proof.intent.root_identity,path,destination_id,snapshot_id,coverage)


def validate_service_backup_receipt(proof,review,receipt):
    """Structural receipt binding, not a substitute for native readback.

    Every selected original must come from the exact sealed Service custody;
    copied files and manifest must occupy distinct identities on the approved
    destination. Projected contents require further native codec readback.
    """
    from re import fullmatch
    from .service_reset_seal import _identity
    from .windows_reset_backup import WindowsResetBackupReview,WindowsResetBackupReceipt,_leaf
    from .reset_backup_logical import radio_aggregate
    if type(review) is not WindowsResetBackupReview or type(receipt) is not WindowsResetBackupReceipt:
        raise RecoveryRequired()
    if (review!=bind_service_backup_review(proof,destination=str(review.destination),
        destination_identity=review.destination_identity,snapshot_id=review.snapshot_id,
        partial_acknowledged=True) or receipt.review!=review):
        raise RecoveryRequired()
    originals={name:record for name,_,record,_ in proof.custody.file_proofs}
    occupied={ident for _,ident,_ in proof.custody.directory_proofs}
    occupied.update(record[0] for record in originals.values())
    occupied.add(review.destination_identity)
    def copied(identity):
        try: canonical=_identity(identity)
        except (ValueError,TypeError,StalePlan):raise RecoveryRequired() from None
        if type(identity) is not tuple or canonical[0]!=review.destination_identity[0] or canonical in occupied:
            raise RecoveryRequired()
        occupied.add(canonical)
    copied(receipt.directory);copied(receipt.manifest)
    if type(receipt.rows) is not tuple or len(receipt.rows)!=len(review.partial_coverage.selected):
        raise RecoveryRequired()
    for i,(name,row) in enumerate(zip(review.partial_coverage.selected,receipt.rows,strict=True),1):
        if type(row) is not tuple or len(row)!=7:
            raise RecoveryRequired()
        ident,size,_,digest=originals[name]
        if (row[:5]!=(name,_leaf(name,i),ident,size,digest) or
            type(row[5]) is not str or not fullmatch(r"[0-9a-f]{64}",row[5]) or
            radio_aggregate(name) and row[5]!=digest):
            raise RecoveryRequired()
        copied(row[6])
    return receipt


def encode_service_backup_receipt(receipt):
    from .windows_reset_backup import WindowsResetBackupReceipt
    if type(receipt) is not WindowsResetBackupReceipt:
        raise RecoveryRequired()
    review=receipt.review
    return dict(destination=str(review.destination),destination_identity=review.destination_identity,
        snapshot_id=review.snapshot_id,directory=receipt.directory,manifest=receipt.manifest,rows=receipt.rows)


def decode_service_backup_receipt(base,value):
    from .windows_reset_backup import WindowsResetBackupReceipt
    from .service_reset_seal import _identity
    if type(value) is not dict or value.keys()!={"destination","destination_identity","snapshot_id","directory","manifest","rows"}:
        raise RecoveryRequired()
    try:
        review=bind_service_backup_review(base,destination=value["destination"],
            destination_identity=value["destination_identity"],snapshot_id=value["snapshot_id"],partial_acknowledged=True)
        rows=tuple((name,leaf,_identity(src),size,source_digest,digest,_identity(dst))
            for name,leaf,src,size,source_digest,digest,dst in value["rows"])
        receipt=WindowsResetBackupReceipt(review,_identity(value["directory"]),_identity(value["manifest"]),rows)
        return validate_service_backup_receipt(base,review,receipt)
    except (TypeError,ValueError,StalePlan):
        raise RecoveryRequired() from None
