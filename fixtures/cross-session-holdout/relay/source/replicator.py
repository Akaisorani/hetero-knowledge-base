def accept_batch(envelope, journal):
    key = envelope['batch_nonce']
    if key in journal:
        return 'duplicate'
    journal[key] = envelope['rows']
    return 'accepted'
